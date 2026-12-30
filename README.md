# Hanu

Hanu is a healthcare savings and payment platform. It is not insurance. People save for
their own healthcare, alone or through a cooperative, and Hanu pays partner clinics
directly for consultations and lab tests.

AI agents read each bill and flag anything that looks wrong. Written rules judge the
result, and only a person can refuse a payment.

This repository holds an early prototype.

## Hanu on Stellar (Stellar Hacks: Full Orbit)

**Who it is for:** members of savings cooperatives in Nigeria, and the families abroad who
help pay for their care. Hanu itself is run by a cooperative with paying members.

Hanu's promise is that AI reads each bill, written rules judge it, and only a person can
pay or refuse it. Before this hackathon, Hanu's own server enforced that. On Stellar, a
Soroban contract does: members' savings sit in a vault held in a dollar stablecoin, and
the AI agent's account **cannot** move money even if its key is stolen.

| Account | What the vault lets it do |
|---|---|
| admin | Deploys the vault, adds agents, reviewers and partner clinics. Cannot file, pay or deny. |
| agent | The AI bill reader. Can only call `file_claim`, which records the bill's amount, the rules' flags and a SHA-256 of the photo, and moves no money. |
| reviewer | Signs staff decisions. `approve` pays a registered clinic from the member's balance in the same transaction; `deny` must carry a reason, which the member sees. |
| clinics | Each partner clinic is paid at its own Stellar address. |
| anyone | `deposit(from, hanu_id, amount)`: the member, family abroad, a cooperative, an employer. |

There is no withdraw method. Money leaves the vault only to a registered clinic, for a
filed claim, after a reviewer approves it. No address can be both agent and reviewer, and
the admin can be neither. Every step emits a contract event. Bill photos and names never
go on chain. The contract is [contracts/vault/src/lib.rs](contracts/vault/src/lib.rs).

When Stellar is switched on, the flow is:

1. A member sends a photo. The bill reader and the rules run as before, and the case is saved.
2. The agent account files the claim in the vault. If Stellar is unreachable, the bill is
   still saved and the claim is filed when a reviewer decides.
3. A reviewer approves or denies in the review queue, and the reviewer account signs the
   decision. If the vault refuses (for example, the balance is too low), nothing is
   recorded in Hanu either.
4. The member page shows the balance held in the vault and a link to each payment.

With Stellar on, the rules never pay on their own, even with shadow mode off: only a
reviewer moves money.

### Live on testnet

- Vault: [`CA6A42F73CQ5YY2HV3EF2EP5WWPJ7CYQ44ZHA6XKALZVQZKCQTKF6F4K`](https://stellar.expert/explorer/testnet/contract/CA6A42F73CQ5YY2HV3EF2EP5WWPJ7CYQ44ZHA6XKALZVQZKCQTKF6F4K)
  ([deployed](https://stellar.expert/explorer/testnet/tx/0bc6fda654fad83b2711eed56f43da1a1c318696d75eb3e6bfc63197db5b8314))
- Stablecoin (DEMOUSD, see below): [`CCRRBWRASFBMMKFYLQC347W5VLTFMOTWEV4SSUYN6HI6AHKSD3TVZRQU`](https://stellar.expert/explorer/testnet/contract/CCRRBWRASFBMMKFYLQC347W5VLTFMOTWEV4SSUYN6HI6AHKSD3TVZRQU)
- Agent: [`GAQAR2U5BEEMB6YJQWOBJH5AAXMMJDZ2AILDZRYNFNWWUZGYNWLK47GM`](https://stellar.expert/explorer/testnet/account/GAQAR2U5BEEMB6YJQWOBJH5AAXMMJDZ2AILDZRYNFNWWUZGYNWLK47GM),
  reviewer: [`GA5R46SBIGSQRK4TWT6WVN2V7XYCFKVLGCEDXVMPASY6UGLR7R64ZPBC`](https://stellar.expert/explorer/testnet/account/GA5R46SBIGSQRK4TWT6WVN2V7XYCFKVLGCEDXVMPASY6UGLR7R64ZPBC)
- Family abroad pays $28 into a member's balance: [deposit](https://stellar.expert/explorer/testnet/tx/56b6e748f1dcaa85feb39c33931393c150db842ee823edee73679f141ee79acb)
- A ₦8,500 bill, read by the AI reader from a photo and filed by the agent: [claim #0](https://stellar.expert/explorer/testnet/tx/712fefa0f2968cf2b7aef038a1b7afceb73f745f4c8abd6988061334805893a5),
  then approved by the reviewer and paid to the clinic ($5.67): [payment](https://stellar.expert/explorer/testnet/tx/3f94811ad68fdbc1d85364daee4c481267493460aea9f0b27b6e65011409e2d2)
- A flagged bill filed as [claim #1](https://stellar.expert/explorer/testnet/tx/54cbd3193e660e9a6b733e08b201c27afd1dbb8fc935c0fae8ee52415ecbf066)
  and [denied with a reason](https://stellar.expert/explorer/testnet/tx/1c42a8962f7d7084ae76edf79eb8e7c32fefb6d50fa31a91afd0b96cd0d40843)

`python backend/stellar_setup.py --check` tries, with the agent's own key, to approve a
claim, deny one, move the vault's tokens directly, add another agent and make itself a
reviewer, and tries to file a claim with the admin's key. Each is refused by the contract
or by Stellar's signature checks before a transaction is sent, so these refusals have no
transaction hashes; the command prints the reason for each.

### How to run

You need Python 3.12, Rust, and the [Stellar CLI](https://developers.stellar.org/docs/tools/cli)
30 or later (`soroban-sdk` 30 builds contracts only through it).

```bash
pip install -r backend/requirements.txt
cd contracts/vault && stellar contract build && cd ../..
python backend/stellar_setup.py            # creates testnet accounts from the faucet, deploys, configures
python backend/stellar_setup.py --check    # the safety checks
python backend/stellar_setup.py --demo     # one bill through Hanu and the vault, with transaction links
python backend/dev.py                      # the app at http://127.0.0.1:8000, with Stellar on
```

`stellar_setup.py` writes the new contract IDs and testnet keys to `backend/.env.stellar`
(not committed), and `dev.py` reads it. No secrets are needed to start: the faucet funds
every account. In the app, sign in as the demo member `HN-4821-0937` (PIN `4821`, local demo
only) to send a bill, and at `/review` as `reviewer@hanu.test` / `local-review-only` to
approve or deny it. Without `GROQ_API_KEY` in `backend/.env`, the app uses a mock bill
reader that returns the same canned bill for every photo.

The app's settings are listed at the top of [backend/hanu/config.py](backend/hanu/config.py).
For Stellar: `HANU_STELLAR_VAULT`, `HANU_STELLAR_TOKEN`, `HANU_STELLAR_AGENT_SECRET`,
`HANU_STELLAR_REVIEWER_SECRET`, `HANU_STELLAR_CLINICS`, `STELLAR_NETWORK`, and
`HANU_NAIRA_PER_DOLLAR`.

### What was built during the hackathon

Everything after the tag `pre-stellar-hacks` (14 December 2026 onwards):
`git diff pre-stellar-hacks main` shows it. That is the vault contract and its tests
(`contracts/vault/`), the Stellar client (`backend/hanu/chain.py`), the setup, check and
demo script (`backend/stellar_setup.py`), the wiring into bills and decisions
(`backend/hanu/service.py`), the vault on the member and review pages, and the tests in
`backend/tests/test_stellar.py`. The bill reader, rules, review queue and website existed
before. An earlier version of the vault was written for NEAR in November 2026 (on the
`near` branch). The way bills and decisions call the vault follows that version; the
contract, the Stellar client and the setup script are new.

### What is mocked or not built yet

- **DEMOUSD instead of USDC.** Circle's testnet USDC faucet needs a browser, so the setup
  script issues its own testnet dollar, DEMOUSD. The vault takes any token contract in its
  constructor, so on mainnet it would be given USDC's contract address with no code change.
- **A fixed exchange rate.** Hanu's ledger is in naira and the vault is in dollars, converted
  at `HANU_NAIRA_PER_DOLLAR` (default ₦1,500). The member page shows both.
- **One reviewer account.** All staff decisions are signed by one reviewer key, and Hanu's
  own sign-in records which person made each one. One key per member of staff is not built.
- **Clinics cash out off chain.** Clinics receive the stablecoin at their own address.
  Turning it into naira (through an anchor) is not built.
- **No page for paying in.** `deposit` works for anyone with a Stellar wallet, from the command
  line (`stellar_setup.py --deposit HN-4821-0937 10`), but there is no page for it yet.
- **Refusals are shown by simulation.** The contract refuses before anything is signed, so
  `--check` prints the reasons rather than failed transactions.

### Tests

```bash
cd contracts/vault && cargo test   # the contract: 14 tests, including every refusal above
cd backend && python -m pytest -q  # the app, with the vault replaced by a stand-in
```

## What is here

One service (`backend/`) serves everything:

| Page | Path | Who it is for |
|---|---|---|
| Landing page | `/` | Everyone |
| Member page | `/member` | Members: create a Hanu ID, sign in, see balance, send a bill |
| Review queue | `/review` | Staff: sign in, see each bill, approve or deny |

Behind the pages:

- **Bill reader** (`hanu/extract.py`): a vision model on Groq turns a photo of a clinic
  bill into structured data. It only transcribes; it cannot approve, pay or deny.
- **Rules** (`hanu/rules.py`): written, versioned checks that either approve a bill or
  refer it to a person. The rules never deny.
- **Review and payment** (`hanu/service.py`): a signed-in member of staff approves or
  denies. A denial always needs a reason, which the member sees. Every step is written to
  an audit log.
- **Storage** (`hanu/db.py`): members, staff, clinics, the ledger, cases and bill photos.
  Postgres when `DATABASE_URL` is set, a local SQLite file otherwise.

## What is not built yet

- The price agent and the reminder agent shown on the landing page.
- Real payouts to clinics without Stellar. With Stellar on (see above), the vault pays the clinic's
  testnet address; without it, approving a bill debits the member's balance and records what the clinic is owed.
- Collecting contributions, cooperatives and groups. A new member starts with a zero balance.
- Phone verification at sign-up, PIN reset, and more than one staff account from the interface.
- WhatsApp. Members use the mobile page.

## Run it locally

```bash
pip install -r backend/requirements.txt
python backend/dev.py
```

Then open http://127.0.0.1:8000. This uses a local SQLite file and loads invented demo
members and clinics. The demo members' PIN is `DEMO_PIN` in `backend/hanu/db.py`, and the
local staff account is set at the top of `backend/dev.py`.

Settings go in `backend/.env` (not committed), one `KEY=value` per line. All of them are
listed at the top of `backend/hanu/config.py`. Without `GROQ_API_KEY` the service uses a
mock reader that returns the same canned bill for every photo.

By default the service runs in shadow mode: every bill goes to a person, and the rules
only recommend.

## Deploying

`pyproject.toml` points Vercel at the app. Set these environment variables in the project:

| Variable | What it is |
|---|---|
| `DATABASE_URL` | Postgres connection string, for example from Neon. Tables are created on first start. |
| `GROQ_API_KEY` | Key for the bill reader. |
| `HANU_ADMIN_EMAIL`, `HANU_ADMIN_PASSWORD` | The first staff account, created on first start. |
| `HANU_SEED_DEMO` | Set to `1` only for a demo: it adds demo members whose PIN is public in this repository. |

Without `DATABASE_URL`, a Vercel deployment keeps its data on a temporary disk that is
wiped whenever the function restarts.

## Tests

```bash
cd backend
python -m pytest -q
```

Set `HANU_TEST_DATABASE_URL` to run the same tests on Postgres. Every table in that
database is dropped first, so point it at a throwaway database only.
