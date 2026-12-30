"""Hanu with the Stellar vault switched on, against an in-memory stand-in for the contract.

The stand-in enforces the same rules as contracts/vault/src/lib.rs: only the agent files,
only the reviewer decides, only registered clinics are paid, and never more than the
member's balance. The real contract is tested in contracts/vault/src/test.rs, and on
testnet by stellar_setup.py --check.
"""
import pytest

from hanu import chain
from test_flow import AMINA, CHINEDU, app  # noqa: F401  (the app fixture)

SABON_GARI = "GSABONGARI"
UNITY = "GUNITY"


class FakeVault:
    def __init__(self):
        self.balances = {AMINA: chain.units(4200000), CHINEDU: chain.units(600000)}
        self.claims, self.calls, self.refuse = [], [], None

    def _tx(self, name):
        self.calls.append(name)
        if self.refuse:
            raise chain.ChainError(self.refuse)
        return f"tx{len(self.calls)}"

    def file_claim(self, hanu_id, amount_kobo, clinic, sha, rules_version, flags):
        tx = self._tx("file_claim")
        assert len(sha) == 64
        self.claims.append({"status": "Filed", "hanu_id": hanu_id, "amount": chain.units(amount_kobo),
                            "clinic": clinic, "flags": flags})
        return {"tx": tx, "value": len(self.claims) - 1}

    def approve(self, claim_id, amount_kobo, clinic, note):
        claim, amount = self.claims[claim_id], chain.units(amount_kobo)
        if clinic not in (SABON_GARI, UNITY):
            raise chain.ChainError("The vault refused: this clinic is not registered in the vault")
        if amount > self.balances[claim["hanu_id"]]:
            raise chain.ChainError("The vault refused: the member's balance in the vault is too low")
        if amount != claim["amount"] and not note:
            raise chain.ChainError("The vault refused: paying a different amount from the bill needs a note")
        tx = self._tx("approve")
        assert claim["status"] == "Filed"
        self.balances[claim["hanu_id"]] -= amount
        claim.update(status="Paid", paid_to=clinic, paid=amount)
        return {"tx": tx, "value": None}

    def deny(self, claim_id, reason):
        tx = self._tx("deny")
        assert reason
        self.claims[claim_id].update(status="Denied", note=reason)
        return {"tx": tx, "value": None}

    def balance_units(self, hanu_id):
        return self.balances[hanu_id]


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    monkeypatch.setenv("HANU_STELLAR_VAULT", "CVAULT")
    monkeypatch.setenv("HANU_STELLAR_CLINICS", f"Sabon Gari Family Clinic={SABON_GARI};Unity Diagnostics={UNITY}")
    fake = FakeVault()
    for name in ("file_claim", "approve", "deny", "balance_units"):
        monkeypatch.setattr(chain, name, getattr(fake, name))
    monkeypatch.setattr(chain, "agent_address", lambda: "GAGENT")
    monkeypatch.setattr(chain, "reviewer_address", lambda: "GREVIEWER")
    return fake


def test_rules_never_pay_on_their_own_when_on_chain(app, vault):
    out = app.submit()  # a clean bill, with shadow mode off
    assert out["status"] == "needs_review"
    assert vault.calls == ["file_claim"]
    assert vault.claims[0]["clinic"] == SABON_GARI
    case = app.case(out["case_id"])
    assert case["chain"]["claim_id"] == 0
    assert case["chain"]["file_tx_url"] == "https://stellar.expert/explorer/testnet/tx/tx1"
    assert "filed_on_chain" in [a["event"] for a in case["audit"]]


def test_reviewer_approval_pays_the_clinic_from_the_vault(app, vault):
    out = app.submit()
    res = app.decide(out["case_id"], action="approve")
    assert res.status_code == 200, res.text
    case = res.json()
    assert case["status"] == "approved" and case["balance_kobo"] == 3350000
    assert vault.claims[0]["status"] == "Paid" and vault.claims[0]["paid_to"] == SABON_GARI
    assert vault.balances[AMINA] == chain.units(4200000) - chain.units(850000)
    assert case["chain"]["decide_tx_url"].endswith("/tx/tx2")
    paid = [a for a in case["audit"] if a["event"] == "paid_on_chain"][0]
    assert paid["actor"] == "reviewer:GREVIEWER" and paid["detail"]["amount"] == "$5.67"


def test_denial_is_recorded_on_chain_with_its_reason(app, vault):
    out = app.submit()
    res = app.decide(out["case_id"], action="deny", reason="This is a pharmacy receipt.")
    assert res.status_code == 200, res.text
    assert vault.claims[0] == {**vault.claims[0], "status": "Denied", "note": "This is a pharmacy receipt."}
    assert vault.balances[AMINA] == chain.units(4200000)


def test_a_vault_refusal_changes_nothing_in_hanu(app, vault):
    out = app.submit()
    vault.balances[AMINA] = 0  # the vault holds less than Hanu's ledger thinks
    res = app.decide(out["case_id"], action="approve")
    assert res.status_code == 502 and "balance in the vault is too low" in res.json()["detail"]
    case = app.case(out["case_id"])
    assert case["status"] == "needs_review" and case["balance_kobo"] == 4200000
    assert case["chain"]["decide_tx_url"] is None


def test_partial_payment_carries_the_note(app, vault):
    out = app.submit(sender=CHINEDU, patient_name="Chinedu Okafor", total_naira=8500)
    res = app.decide(out["case_id"], action="approve", pay_amount_naira=6000,
                     reason="Balance covers ₦6,000; member pays the rest.")
    assert res.status_code == 200, res.text
    assert vault.balances[CHINEDU] == 0 and vault.claims[0]["paid"] == chain.units(600000)


def test_a_clinic_without_a_stellar_address_is_not_paid(app, vault, monkeypatch):
    monkeypatch.setenv("HANU_STELLAR_CLINICS", f"Unity Diagnostics={UNITY}")
    out = app.submit()
    res = app.decide(out["case_id"], action="approve")
    assert res.status_code == 422 and "no Stellar address" in res.json()["detail"]
    assert "approve" not in vault.calls


def test_a_claim_that_failed_to_file_is_filed_at_review(app, vault):
    vault.refuse = "Stellar call failed: RPC down"
    out = app.submit()
    assert out["status"] == "needs_review"
    case = app.case(out["case_id"])
    assert case["chain"]["claim_id"] is None
    assert "chain_file_failed" in [a["event"] for a in case["audit"]]
    vault.refuse = None
    assert app.decide(out["case_id"], action="approve").status_code == 200
    assert vault.calls == ["file_claim", "file_claim", "approve"]


def test_member_sees_the_vault(app):
    from hanu import db
    member = app.anonymous.post("/api/member/login", json={"hanu_id": AMINA, "pin": db.DEMO_PIN}).json()
    me = app.anonymous.get("/api/member/me", headers={"Authorization": "Bearer " + member["token"]}).json()
    assert me["stellar"]["vault"] == "CVAULT"
    assert me["stellar"]["balance"] == "$28.00"
    assert me["stellar"]["vault_url"].endswith("/contract/CVAULT")


# --- The client ----------------------------------------------------------------------

def test_amounts_convert_at_the_demo_rate(monkeypatch):
    monkeypatch.setenv("HANU_NAIRA_PER_DOLLAR", "1500")
    assert chain.units(4200000) == 28 * chain.UNITS_PER_DOLLAR  # ₦42,000 is $28
    assert chain.kobo_from_units(28 * chain.UNITS_PER_DOLLAR) == 4200000
    assert chain.dollars(chain.units(850000)) == "$5.67"


def test_contract_errors_are_explained(monkeypatch):
    monkeypatch.setenv("HANU_STELLAR_VAULT", "CVAULT")
    err = Exception("HostError: Error(Contract, #7)\nmore detail")
    assert chain.explain(err) == "The vault refused: the member's balance in the vault is too low"
    # The same code from another contract (the token) is not read as a vault error.
    assert chain.explain(err, "CTOKEN").startswith("Stellar call failed: HostError")
    assert "not signed" in chain.explain(Exception("Error(Auth, InvalidAction)"))


def test_send_refuses_a_call_that_needs_someone_elses_signature(monkeypatch):
    from stellar_sdk import Keypair

    class Assembled:
        sent = False

        def needs_non_invoker_signing_by(self):
            return {"GADMIN"}

        def sign_and_submit(self):
            Assembled.sent = True

    class Client:
        def invoke(self, *args, **kwargs):
            return Assembled()

    monkeypatch.setattr(chain, "_client", lambda contract_id=None: Client())
    with pytest.raises(chain.ChainError, match="needs the signature of GADMIN"):
        chain.send(Keypair.random(), "add_agent", [])
    assert not Assembled.sent
