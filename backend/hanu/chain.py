"""Stellar: the Hanu vault contract, which holds members' savings and pays clinics.

When HANU_STELLAR_VAULT is set, every bill is filed on chain by the agent account and
every decision is made on chain by the reviewer account. The two accounts have different
keys, and the contract lets only the reviewer move money. When it is not set, Hanu runs
as before, on its own database only.

Balances in the vault are in a dollar stablecoin with 7 decimals. Hanu's own ledger is in
naira, so amounts are converted at HANU_NAIRA_PER_DOLLAR (a fixed demo rate).
"""
import re

from stellar_sdk import Keypair, scval
from stellar_sdk.contract import ContractClient

from . import config

UNITS_PER_DOLLAR = 10**7
MAX_TEXT = 500
MAX_FLAGS = 20

# The vault's error codes (contracts/vault/src/lib.rs), in words staff can act on.
CONTRACT_ERRORS = {
    1: "this account is not one of the vault's agents",
    2: "this account is not one of the vault's reviewers",
    3: "an account cannot hold two roles",
    4: "this clinic is not registered in the vault",
    5: "the vault has no such claim",
    6: "the vault has already decided this claim",
    7: "the member's balance in the vault is too low",
    8: "the amount must be more than zero",
    9: "a denial needs a reason",
    10: "paying a different amount from the bill needs a note",
    11: "the Hanu ID is not valid",
    12: "a note or flag is too long",
}


class ChainError(Exception):
    """A Stellar call that failed. The message is safe to show to staff."""


def enabled() -> bool:
    return bool(config.stellar_vault())


# --- Amounts -----------------------------------------------------------------------

def units(kobo: int) -> int:
    """Kobo to the stablecoin's smallest unit, at the demo exchange rate."""
    return int(kobo) * UNITS_PER_DOLLAR // (config.naira_per_dollar() * 100)


def kobo_from_units(amount: int) -> int:
    return int(amount) * config.naira_per_dollar() * 100 // UNITS_PER_DOLLAR


def dollars(amount: int) -> str:
    return f"${int(amount) / UNITS_PER_DOLLAR:,.2f}"


# --- Links -------------------------------------------------------------------------

def tx_url(tx_hash: str | None) -> str | None:
    return f"{config.stellar_explorer_url()}/tx/{tx_hash}" if tx_hash else None


def contract_url(contract_id: str) -> str:
    return f"{config.stellar_explorer_url()}/contract/{contract_id}"


def account_url(address: str) -> str:
    return f"{config.stellar_explorer_url()}/account/{address}"


def clinic_account(name: str) -> str | None:
    return config.stellar_clinics().get(name)


# --- Calls -------------------------------------------------------------------------

def _client(contract_id: str | None = None) -> ContractClient:
    return ContractClient(contract_id or config.stellar_vault(), config.stellar_rpc_url(),
                          config.stellar_passphrase())


def explain(exc: Exception, contract_id: str | None = None) -> str:
    text = str(exc)
    match = re.search(r"Error\(Contract, #(\d+)\)", text)
    is_vault = (contract_id or config.stellar_vault()) == config.stellar_vault()
    if match and is_vault and int(match.group(1)) in CONTRACT_ERRORS:
        return f"The vault refused: {CONTRACT_ERRORS[int(match.group(1))]}"
    if "Error(Auth" in text:
        return "Refused: the transaction is not signed by the account it acts for"
    first = text.strip().splitlines()[0] if text.strip() else type(exc).__name__
    return f"Stellar call failed: {first[:300]}"


def send(signer: Keypair, function: str, params: list, contract_id: str | None = None) -> dict:
    """Simulate, sign, send and wait for one contract call. Returns
    {"tx": hash, "value": the function's return value}. Raises ChainError if the
    contract refuses or the network fails; then nothing has changed on chain.

    Every call Hanu makes is authorised by the signer alone. A call that would also need
    someone else's signature (the admin's, or the vault's own) is refused before sending."""
    try:
        tx = _client(contract_id).invoke(function, params, source=signer.public_key, signer=signer,
                                         parse_result_xdr_fn=scval.to_native)
        others = tx.needs_non_invoker_signing_by()
    except Exception as exc:  # a refusal, a failed simulation, or the network
        raise ChainError(explain(exc, contract_id)) from exc
    if others:
        raise ChainError("Refused: this needs the signature of " + ", ".join(sorted(others))
                         + f", not {signer.public_key}")
    try:
        value = tx.sign_and_submit()
    except Exception as exc:
        raise ChainError(explain(exc, contract_id)) from exc
    return {"tx": tx.send_transaction_response.hash, "value": value}


def view(function: str, params: list | None = None, contract_id: str | None = None):
    try:
        return _client(contract_id).invoke(function, params or [],
                                           parse_result_xdr_fn=scval.to_native).result()
    except Exception as exc:
        raise ChainError(explain(exc, contract_id)) from exc


def _agent() -> Keypair:
    return Keypair.from_secret(config.stellar_agent_secret())


def _reviewer() -> Keypair:
    return Keypair.from_secret(config.stellar_reviewer_secret())


def agent_address() -> str:
    return _agent().public_key


def reviewer_address() -> str:
    return _reviewer().public_key


def _text(value: str) -> str:
    return (value or "")[:MAX_TEXT]


# --- Hanu vault --------------------------------------------------------------------

def file_claim(hanu_id: str, amount_kobo: int, clinic: str | None, bill_sha256: str,
               rules_version: str, flags: list[str]) -> dict:
    """Signed by the agent. The vault lets it do this and nothing else."""
    agent = _agent()
    return send(agent, "file_claim", [
        scval.to_address(agent.public_key),
        scval.to_string(hanu_id),
        scval.to_int128(units(amount_kobo)),
        scval.to_address(clinic) if clinic else scval.to_void(),
        scval.to_bytes(bytes.fromhex(bill_sha256)),
        scval.to_string(_text(rules_version)),
        scval.to_vec([scval.to_string(_text(f)) for f in flags[:MAX_FLAGS]]),
    ])


def approve(claim_id: int, amount_kobo: int, clinic: str, note: str) -> dict:
    """Signed by the reviewer: pays the clinic from the member's balance, in one transaction."""
    reviewer = _reviewer()
    return send(reviewer, "approve", [
        scval.to_address(reviewer.public_key), scval.to_uint64(claim_id),
        scval.to_int128(units(amount_kobo)), scval.to_address(clinic), scval.to_string(_text(note)),
    ])


def deny(claim_id: int, reason: str) -> dict:
    reviewer = _reviewer()
    return send(reviewer, "deny", [
        scval.to_address(reviewer.public_key), scval.to_uint64(claim_id), scval.to_string(_text(reason)),
    ])


def balance_units(hanu_id: str) -> int:
    return int(view("get_balance", [scval.to_string(hanu_id)]))
