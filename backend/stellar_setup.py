"""Set up the Hanu vault on Stellar testnet, then check that its safety rules hold.

    python backend/stellar_setup.py                    create accounts, deploy, configure
    python backend/stellar_setup.py --check            try what the agent must not be able to do
    python backend/stellar_setup.py --demo             send one bill through Hanu and the vault
    python backend/stellar_setup.py --deposit HN-4821-0937 10
                                                       pay $10 into a member's balance

The contract must be built first:  cd contracts/vault && stellar contract build

What it creates, all funded by the testnet faucet:

  admin      deploys the vault and adds agents, reviewers and clinics. It cannot file,
             pay or deny.
  agent      the AI bill reader. The vault lets it file claims and nothing else.
  reviewer   signs staff decisions: approve (which pays the clinic) and deny.
  issuer     issues DEMOUSD, a stand-in for USDC on testnet (see README).
  family     a relative abroad who pays into members' balances, to show that anyone can.
  clinics    the two demo partner clinics, which are paid in DEMOUSD.

Keys and contract IDs are written to backend/.env.stellar, which is not committed.
Running it again reuses what is already there.
"""
import argparse
import hashlib
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from stellar_sdk import Asset, Keypair, SorobanServer, TransactionBuilder, scval  # noqa: E402
from stellar_sdk.soroban_rpc import GetTransactionStatus, SendTransactionStatus  # noqa: E402
from stellar_sdk.xdr import TransactionMeta  # noqa: E402

from dev_env import load_env  # noqa: E402

ENV_FILE = HERE / ".env.stellar"
WASM = HERE.parent / "contracts" / "vault" / "target" / "wasm32v1-none" / "release" / "hanu_vault.wasm"
ASSET_CODE = "DEMOUSD"
FRIENDBOT = "https://friendbot.stellar.org"
CLINICS = ["Sabon Gari Family Clinic", "Unity Diagnostics"]  # db.DEMO_PARTNER_CLINICS
DEMO_DEPOSITS = {"HN-4821-0937": 28, "HN-1107-5520": 4}  # dollars: ₦42,000 and ₦6,000 at ₦1,500
FAMILY_FLOAT = 1000  # DEMOUSD the issuer gives the family account

load_env()
from hanu import chain, config  # noqa: E402

server = SorobanServer(config.stellar_rpc_url())


# --- .env.stellar --------------------------------------------------------------------

def read_state() -> dict:
    state = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                state[key.strip()] = value.strip()
    return state


def write_state(state: dict) -> None:
    lines = ["# Written by stellar_setup.py. Testnet keys: never commit this file.",
             "# The app needs only the HANU_STELLAR_* and STELLAR_NETWORK lines."]
    lines += [f"{k}={v}" for k, v in state.items()]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def keypair(state: dict, name: str) -> Keypair:
    key = f"STELLAR_{name.upper()}_SECRET"
    if key not in state:
        state[key] = Keypair.random().secret
        write_state(state)
    return Keypair.from_secret(state[key])


# --- Network -------------------------------------------------------------------------

def fund(kp: Keypair, label: str) -> None:
    if _exists(kp.public_key):
        return
    resp = httpx.get(FRIENDBOT, params={"addr": kp.public_key}, timeout=60)
    if resp.status_code != 200 and not _exists(kp.public_key):
        sys.exit(f"The testnet faucet could not fund {label}: {resp.text[:200]}")
    print(f"  funded {label}: {kp.public_key}")


def _exists(address: str) -> bool:
    try:
        server.load_account(address)
        return True
    except Exception:
        return False


def submit(build, signers: list[Keypair], soroban: bool = False):
    """Build a transaction from the first signer's account, sign, send and wait.
    Returns (hash, return value or None)."""
    source = server.load_account(signers[0].public_key)
    builder = TransactionBuilder(source, config.stellar_passphrase(), base_fee=10_000).set_timeout(120)
    tx = build(builder).build()
    if soroban:
        tx = server.prepare_transaction(tx)
    for kp in signers:
        tx.sign(kp)
    sent = server.send_transaction(tx)
    if sent.status == SendTransactionStatus.ERROR:
        raise RuntimeError(f"Transaction rejected: {sent.error_result_xdr}")
    for _ in range(60):
        got = server.get_transaction(sent.hash)
        if got.status != GetTransactionStatus.NOT_FOUND:
            break
        time.sleep(1)
    if got.status != GetTransactionStatus.SUCCESS:
        raise RuntimeError(f"Transaction {sent.hash} failed: {got.result_xdr}")
    value = None
    if soroban and got.result_meta_xdr:
        meta = TransactionMeta.from_xdr(got.result_meta_xdr)
        body = meta.v4 or meta.v3
        if body and body.soroban_meta and body.soroban_meta.return_value:
            value = scval.to_native(body.soroban_meta.return_value)
    return sent.hash, value


def trust(kp: Keypair, asset: Asset, label: str) -> None:
    """Add a trustline so the account can hold the stablecoin. Adding it again is harmless."""
    submit(lambda b: b.append_change_trust_op(asset), [kp])
    print(f"  {label} can hold {ASSET_CODE}")


# --- Setup ---------------------------------------------------------------------------

def setup() -> None:
    if not WASM.exists():
        sys.exit(f"Build the contract first: cd contracts/vault && stellar contract build\n(missing {WASM})")
    state = read_state()
    state.setdefault("STELLAR_NETWORK", config.stellar_network())
    accounts = {name: keypair(state, name) for name in ("admin", "agent", "reviewer", "issuer", "family")}
    clinic_keys = {name: keypair(state, f"clinic{i + 1}") for i, name in enumerate(CLINICS)}

    print("Accounts")
    for name, kp in [*accounts.items(), *clinic_keys.items()]:
        fund(kp, name)

    asset = Asset(ASSET_CODE, accounts["issuer"].public_key)
    token = asset.contract_id(config.stellar_passphrase())
    if state.get("HANU_STELLAR_TOKEN") != token:
        print(f"Stablecoin {ASSET_CODE}")
        for name, kp in [("family", accounts["family"]), *clinic_keys.items()]:
            trust(kp, asset, name)
        submit(lambda b: b.append_payment_op(accounts["family"].public_key, asset, str(FAMILY_FLOAT)),
               [accounts["issuer"]])
        try:
            submit(lambda b: b.append_create_stellar_asset_contract_from_asset_op(asset),
                   [accounts["admin"]], soroban=True)
        except RuntimeError:
            pass  # already deployed
        state["HANU_STELLAR_TOKEN"] = token
        write_state(state)
        print(f"  token contract {token}")

    if not state.get("HANU_STELLAR_VAULT"):
        print("Vault")
        wasm = WASM.read_bytes()
        tx, _ = submit(lambda b: b.append_upload_contract_wasm_op(wasm), [accounts["admin"]], soroban=True)
        print(f"  uploaded the contract ({len(wasm):,} bytes): {chain.tx_url(tx)}")
        admin = accounts["admin"].public_key
        tx, vault = submit(lambda b: b.append_create_contract_op(
            hashlib.sha256(wasm).digest(), admin,
            constructor_args=[scval.to_address(admin), scval.to_address(token)]),
            [accounts["admin"]], soroban=True)
        state["HANU_STELLAR_VAULT"] = vault.address if hasattr(vault, "address") else str(vault)
        write_state(state)
        print(f"  deployed {state['HANU_STELLAR_VAULT']}: {chain.tx_url(tx)}")
    vault = state["HANU_STELLAR_VAULT"]

    roles = chain.view("get_roles", contract_id=vault)
    agents, reviewers = [str(a.address) for a in roles["agents"]], [str(a.address) for a in roles["reviewers"]]
    admin = accounts["admin"]
    if accounts["agent"].public_key not in agents:
        r = chain.send(admin, "add_agent", [scval.to_address(accounts["agent"].public_key)], vault)
        print(f"  agent added: {chain.tx_url(r['tx'])}")
    if accounts["reviewer"].public_key not in reviewers:
        r = chain.send(admin, "add_reviewer", [scval.to_address(accounts["reviewer"].public_key)], vault)
        print(f"  reviewer added: {chain.tx_url(r['tx'])}")
    registered = {str(a.address) for a in chain.view("get_clinics", contract_id=vault)}
    for name, kp in clinic_keys.items():
        if kp.public_key not in registered:
            r = chain.send(admin, "add_clinic", [scval.to_address(kp.public_key), scval.to_string(name)], vault)
            print(f"  clinic added, {name}: {chain.tx_url(r['tx'])}")

    for hanu_id, dollars in DEMO_DEPOSITS.items():
        if int(chain.view("get_balance", [scval.to_string(hanu_id)], vault)) == 0:
            deposit(state, hanu_id, dollars)

    state["HANU_STELLAR_AGENT_SECRET"] = state["STELLAR_AGENT_SECRET"]
    state["HANU_STELLAR_REVIEWER_SECRET"] = state["STELLAR_REVIEWER_SECRET"]
    state["HANU_STELLAR_CLINICS"] = ";".join(f"{n}={kp.public_key}" for n, kp in clinic_keys.items())
    write_state(state)

    print("\nDone. backend/.env.stellar holds the settings; python backend/dev.py reads it.")
    print(f"Vault:    {chain.contract_url(vault)}")
    print(f"Agent:    {chain.account_url(accounts['agent'].public_key)}")
    print(f"Reviewer: {chain.account_url(accounts['reviewer'].public_key)}")


def deposit(state: dict, hanu_id: str, dollars: float) -> None:
    family = keypair(state, "family")
    amount = int(round(dollars * chain.UNITS_PER_DOLLAR))
    r = chain.send(family, "deposit", [scval.to_address(family.public_key), scval.to_string(hanu_id),
                                       scval.to_int128(amount)], state["HANU_STELLAR_VAULT"])
    print(f"  family paid {chain.dollars(amount)} into {hanu_id}, balance now "
          f"{chain.dollars(r['value'])}: {chain.tx_url(r['tx'])}")


# --- Safety checks -------------------------------------------------------------------

def check() -> None:
    """Try, with the agent's own key, everything the agent must not be able to do. Each
    attempt must be refused. Refusals happen in simulation, so no transaction is sent."""
    state = read_state()
    vault, token = state.get("HANU_STELLAR_VAULT"), state.get("HANU_STELLAR_TOKEN")
    if not vault:
        sys.exit("Run python backend/stellar_setup.py first.")
    agent = Keypair.from_secret(state["STELLAR_AGENT_SECRET"])
    admin = Keypair.from_secret(state["STELLAR_ADMIN_SECRET"])
    clinic = Keypair.from_secret(state["STELLAR_CLINIC1_SECRET"]).public_key
    family = Keypair.from_secret(state["STELLAR_FAMILY_SECRET"]).public_key  # can hold the token
    me = scval.to_address(agent.public_key)
    count = int(chain.view("get_claim_count", contract_id=vault))
    claim = scval.to_uint64(max(count - 1, 0))
    attempts = [
        ("approve a claim (pay a clinic)", agent, vault, "approve",
         [me, claim, scval.to_int128(1), scval.to_address(clinic), scval.to_string("")]),
        ("deny a claim", agent, vault, "deny", [me, claim, scval.to_string("test")]),
        ("move the vault's tokens directly", agent, token, "transfer",
         [scval.to_address(vault), scval.to_address(family), scval.to_int128(1)]),
        ("add another agent", agent, vault, "add_agent", [scval.to_address(Keypair.random().public_key)]),
        ("make itself a reviewer", agent, vault, "add_reviewer", [me]),
        ("file a claim", admin, vault, "file_claim",
         [scval.to_address(admin.public_key), scval.to_string("HN-4821-0937"), scval.to_int128(1),
          scval.to_void(), scval.to_bytes(bytes(32)), scval.to_string("check"), scval.to_vec([])]),
    ]
    failures = 0
    for label, signer, contract, function, params in attempts:
        who = "agent" if signer is agent else "admin"
        try:
            r = chain.send(signer, function, params, contract)
            failures += 1
            print(f"FAIL  the {who} could {label}: {chain.tx_url(r['tx'])}")
        except chain.ChainError as exc:
            print(f"ok    the {who} cannot {label}. {exc}")
    roles = chain.view("get_roles", contract_id=vault)
    print(f"\nRoles: agents {[str(a.address) for a in roles['agents']]}, "
          f"reviewers {[str(a.address) for a in roles['reviewers']]}")
    sys.exit(1 if failures else 0)


# --- Demo ----------------------------------------------------------------------------

def demo() -> None:
    """One bill through the whole of Hanu, on a throwaway local database and the real
    testnet vault: the member sends a photo, the bill reader and rules run, the agent files
    the claim, and a reviewer approves it, which pays the clinic from the vault."""
    import io
    import os
    import tempfile

    from PIL import Image

    state = read_state()
    if not state.get("HANU_STELLAR_VAULT"):
        sys.exit("Run python backend/stellar_setup.py first.")
    for key in ("HANU_STELLAR_VAULT", "HANU_STELLAR_TOKEN", "HANU_STELLAR_AGENT_SECRET",
                "HANU_STELLAR_REVIEWER_SECRET", "HANU_STELLAR_CLINICS"):
        os.environ[key] = state[key]
    os.environ.update(HANU_DATA_DIR=tempfile.mkdtemp(prefix="hanu-demo-"), HANU_SEED_DEMO="1",
                      HANU_EXTRACTOR="mock", HANU_ADMIN_EMAIL="demo@hanu.test",
                      HANU_ADMIN_PASSWORD="demo-only", HANU_ADMIN_NAME="Demo Reviewer")
    os.environ.pop("DATABASE_URL", None)
    from hanu import db, service

    hanu_id = "HN-4821-0937"
    if chain.balance_units(hanu_id) < 6 * chain.UNITS_PER_DOLLAR:
        deposit(state, hanu_id, 28)  # earlier demo runs have spent the balance
    print(f"Vault balance for {hanu_id}: {chain.dollars(chain.balance_units(hanu_id))}")

    db.init()
    photo = io.BytesIO()
    Image.new("RGB", (64, 64), (240, 236, 228)).save(photo, "PNG")
    receipt = service.submit_bill(hanu_id, photo.getvalue())
    conn = db.connect()
    try:
        case = service.get_case(conn, receipt["case_id"])
        staff = conn.execute("SELECT * FROM staff LIMIT 1").fetchone()
    finally:
        conn.close()
    print(f"1. Bill read (mock reader): {service.rules.naira(case['total_kobo'])} at {case['clinic_name']}, "
          f"rules recommend {case['recommendation']}, status {case['status']}")
    if case["chain"]["claim_id"] is None:
        sys.exit("The agent could not file the claim: " + str([a for a in case["audit"] if a["event"] == "chain_file_failed"]))
    print(f"2. Agent filed claim #{case['chain']['claim_id']}: {case['chain']['file_tx_url']}")
    decided = service.decide(case["id"], "approve", staff)
    print(f"3. Reviewer approved, vault paid the clinic: {decided['chain']['decide_tx_url']}")
    print(f"Vault balance for {hanu_id} now: {chain.dollars(chain.balance_units(hanu_id))}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # naira signs on Windows consoles
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="run the safety checks")
    parser.add_argument("--demo", action="store_true", help="send one bill through Hanu and the vault")
    parser.add_argument("--deposit", nargs=2, metavar=("HANU_ID", "DOLLARS"))
    args = parser.parse_args()
    if args.check:
        check()
    elif args.demo:
        demo()
    elif args.deposit:
        deposit(read_state(), args.deposit[0], float(args.deposit[1]))
    else:
        setup()
