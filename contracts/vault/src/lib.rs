//! Hanu vault: members' health savings on Stellar, held in a dollar stablecoin.
//!
//! The promise Hanu makes is that AI reads each bill, written rules judge it, and only a
//! person can pay or refuse it. This contract enforces that with roles:
//!
//! * The **admin** adds agents, reviewers and partner clinics. It cannot file, pay or deny.
//! * An **agent** (the AI bill reader) can only file a claim. Filing records the bill and
//!   moves no money, so a stolen agent key cannot pay anyone.
//! * A **reviewer** (a person on Hanu's staff) approves a claim, which pays a partner
//!   clinic from the member's balance in the same transaction, or denies it with a reason.
//!   No address can be both an agent and a reviewer.
//! * **Anyone** can pay into a member's balance: the member, family abroad, a cooperative,
//!   an employer.
//!
//! There is no withdraw method. Money leaves the vault only to a registered clinic, for a
//! filed claim, after a reviewer approves it. Bill photos and names never go on chain: a
//! claim carries the Hanu ID, the amount, the rules' flags and a SHA-256 of the photo.
#![no_std]

use soroban_sdk::{
    contract, contracterror, contractevent, contractimpl, contracttype, token, Address, BytesN, Env,
    Map, String, Vec,
};

#[cfg(test)]
mod test;

const DAY_IN_LEDGERS: u32 = 17_280;
const BUMP_THRESHOLD: u32 = 30 * DAY_IN_LEDGERS;
const BUMP_TO: u32 = 120 * DAY_IN_LEDGERS;
const MAX_HANU_ID_LEN: u32 = 32;
const MAX_TEXT_LEN: u32 = 500;
const MAX_FLAGS: u32 = 20;

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum Error {
    NotAgent = 1,
    NotReviewer = 2,
    /// An address cannot be both agent and reviewer, and the admin can be neither.
    RoleConflict = 3,
    UnknownClinic = 4,
    NoSuchClaim = 5,
    AlreadyDecided = 6,
    InsufficientBalance = 7,
    BadAmount = 8,
    /// A denial must say why. The member sees the reason.
    ReasonRequired = 9,
    /// Paying a different amount from the one filed needs a note.
    NoteRequired = 10,
    BadHanuId = 11,
    TextTooLong = 12,
}

#[contracttype]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Status {
    Filed,
    Paid,
    Denied,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Claim {
    pub id: u64,
    pub hanu_id: String,
    /// What the bill reader read, in the token's smallest unit.
    pub amount: i128,
    /// The clinic the bill came from, when it is a partner with an address.
    pub clinic: Option<Address>,
    pub bill_sha256: BytesN<32>,
    pub rules_version: String,
    pub flags: Vec<String>,
    pub filed_by: Address,
    pub filed_at: u64,
    pub status: Status,
    pub decided_by: Option<Address>,
    pub decided_at: u64,
    pub paid: i128,
    pub paid_to: Option<Address>,
    /// The reviewer's note on an approval, or the reason for a denial.
    pub note: String,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Roles {
    pub admin: Address,
    pub token: Address,
    pub agents: Vec<Address>,
    pub reviewers: Vec<Address>,
}

#[contracttype]
#[derive(Clone)]
enum Key {
    Admin,
    Token,
    Agents,
    Reviewers,
    Clinics,
    ClaimCount,
    Balance(String),
    Claim(u64),
}

// --- Events: every step can be followed on the explorer -------------------------------

#[contractevent]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Deposited {
    #[topic]
    pub hanu_id: String,
    pub from: Address,
    pub amount: i128,
    pub balance: i128,
}

#[contractevent]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ClaimFiled {
    #[topic]
    pub claim_id: u64,
    pub hanu_id: String,
    pub amount: i128,
    pub agent: Address,
    pub bill_sha256: BytesN<32>,
    pub flags: u32,
}

#[contractevent]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ClaimPaid {
    #[topic]
    pub claim_id: u64,
    pub hanu_id: String,
    pub amount: i128,
    pub clinic: Address,
    pub reviewer: Address,
}

#[contractevent]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ClaimDenied {
    #[topic]
    pub claim_id: u64,
    pub hanu_id: String,
    pub reviewer: Address,
    pub reason: String,
}

#[contractevent]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct RoleChanged {
    #[topic]
    pub role: String,
    pub account: Address,
    pub added: bool,
}

#[contract]
pub struct HanuVault;

#[contractimpl]
impl HanuVault {
    /// `token` is the stablecoin's contract address (USDC on mainnet).
    pub fn __constructor(env: Env, admin: Address, token: Address) {
        let s = env.storage().instance();
        s.set(&Key::Admin, &admin);
        s.set(&Key::Token, &token);
        s.set(&Key::Agents, &Vec::<Address>::new(&env));
        s.set(&Key::Reviewers, &Vec::<Address>::new(&env));
        s.set(&Key::Clinics, &Map::<Address, String>::new(&env));
        s.set(&Key::ClaimCount, &0u64);
    }

    // --- Admin ---------------------------------------------------------------------

    pub fn add_agent(env: Env, account: Address) -> Result<(), Error> {
        let admin = require_admin(&env);
        if account == admin || list(&env, &Key::Reviewers).contains(&account) {
            return Err(Error::RoleConflict);
        }
        add_to(&env, &Key::Agents, &account);
        RoleChanged { role: String::from_str(&env, "agent"), account, added: true }.publish(&env);
        Ok(())
    }

    pub fn remove_agent(env: Env, account: Address) {
        require_admin(&env);
        remove_from(&env, &Key::Agents, &account);
        RoleChanged { role: String::from_str(&env, "agent"), account, added: false }.publish(&env);
    }

    pub fn add_reviewer(env: Env, account: Address) -> Result<(), Error> {
        let admin = require_admin(&env);
        if account == admin || list(&env, &Key::Agents).contains(&account) {
            return Err(Error::RoleConflict);
        }
        add_to(&env, &Key::Reviewers, &account);
        RoleChanged { role: String::from_str(&env, "reviewer"), account, added: true }.publish(&env);
        Ok(())
    }

    pub fn remove_reviewer(env: Env, account: Address) {
        require_admin(&env);
        remove_from(&env, &Key::Reviewers, &account);
        RoleChanged { role: String::from_str(&env, "reviewer"), account, added: false }.publish(&env);
    }

    pub fn add_clinic(env: Env, account: Address, name: String) -> Result<(), Error> {
        require_admin(&env);
        check_text(&name)?;
        let mut clinics = clinics(&env);
        clinics.set(account.clone(), name);
        env.storage().instance().set(&Key::Clinics, &clinics);
        RoleChanged { role: String::from_str(&env, "clinic"), account, added: true }.publish(&env);
        Ok(())
    }

    pub fn remove_clinic(env: Env, account: Address) {
        require_admin(&env);
        let mut clinics = clinics(&env);
        clinics.remove(account.clone());
        env.storage().instance().set(&Key::Clinics, &clinics);
        RoleChanged { role: String::from_str(&env, "clinic"), account, added: false }.publish(&env);
    }

    // --- Money in --------------------------------------------------------------------

    /// Anyone can add to a member's balance. Returns the new balance.
    pub fn deposit(env: Env, from: Address, hanu_id: String, amount: i128) -> Result<i128, Error> {
        from.require_auth();
        check_hanu_id(&hanu_id)?;
        if amount <= 0 {
            return Err(Error::BadAmount);
        }
        token::Client::new(&env, &token_address(&env)).transfer(
            &from,
            &env.current_contract_address(),
            &amount,
        );
        let balance = balance(&env, &hanu_id) + amount;
        set_balance(&env, &hanu_id, balance);
        Deposited { hanu_id, from, amount, balance }.publish(&env);
        Ok(balance)
    }

    // --- Claims ------------------------------------------------------------------------

    /// Called by the AI bill reader's account. Records the bill and moves no money.
    pub fn file_claim(
        env: Env,
        agent: Address,
        hanu_id: String,
        amount: i128,
        clinic: Option<Address>,
        bill_sha256: BytesN<32>,
        rules_version: String,
        flags: Vec<String>,
    ) -> Result<u64, Error> {
        agent.require_auth();
        if !list(&env, &Key::Agents).contains(&agent) {
            return Err(Error::NotAgent);
        }
        check_hanu_id(&hanu_id)?;
        check_text(&rules_version)?;
        if amount < 0 {
            return Err(Error::BadAmount);
        }
        if flags.len() > MAX_FLAGS {
            return Err(Error::TextTooLong);
        }
        for flag in flags.iter() {
            check_text(&flag)?;
        }
        let s = env.storage().instance();
        let id: u64 = s.get(&Key::ClaimCount).unwrap_or(0);
        s.set(&Key::ClaimCount, &(id + 1));
        bump_instance(&env);

        let claim = Claim {
            id,
            hanu_id: hanu_id.clone(),
            amount,
            clinic,
            bill_sha256: bill_sha256.clone(),
            rules_version,
            flags: flags.clone(),
            filed_by: agent.clone(),
            filed_at: env.ledger().timestamp(),
            status: Status::Filed,
            decided_by: None,
            decided_at: 0,
            paid: 0,
            paid_to: None,
            note: String::from_str(&env, ""),
        };
        save_claim(&env, &claim);
        ClaimFiled { claim_id: id, hanu_id, amount, agent, bill_sha256, flags: flags.len() }
            .publish(&env);
        Ok(id)
    }

    /// Called by a reviewer. Pays `amount` to a partner clinic from the member's balance,
    /// in the same transaction. A different amount from the one filed needs a note.
    pub fn approve(
        env: Env,
        reviewer: Address,
        claim_id: u64,
        amount: i128,
        clinic: Address,
        note: String,
    ) -> Result<(), Error> {
        reviewer.require_auth();
        if !list(&env, &Key::Reviewers).contains(&reviewer) {
            return Err(Error::NotReviewer);
        }
        let mut claim = open_claim(&env, claim_id)?;
        if !clinics(&env).contains_key(clinic.clone()) {
            return Err(Error::UnknownClinic);
        }
        if amount <= 0 {
            return Err(Error::BadAmount);
        }
        check_text(&note)?;
        if amount != claim.amount && note.len() == 0 {
            return Err(Error::NoteRequired);
        }
        let balance = balance(&env, &claim.hanu_id);
        if amount > balance {
            return Err(Error::InsufficientBalance);
        }
        set_balance(&env, &claim.hanu_id, balance - amount);
        token::Client::new(&env, &token_address(&env)).transfer(
            &env.current_contract_address(),
            &clinic,
            &amount,
        );

        claim.status = Status::Paid;
        claim.decided_by = Some(reviewer.clone());
        claim.decided_at = env.ledger().timestamp();
        claim.paid = amount;
        claim.paid_to = Some(clinic.clone());
        claim.note = note;
        save_claim(&env, &claim);
        ClaimPaid { claim_id, hanu_id: claim.hanu_id, amount, clinic, reviewer }.publish(&env);
        Ok(())
    }

    /// Called by a reviewer. A denial must carry a reason, which the member sees.
    pub fn deny(env: Env, reviewer: Address, claim_id: u64, reason: String) -> Result<(), Error> {
        reviewer.require_auth();
        if !list(&env, &Key::Reviewers).contains(&reviewer) {
            return Err(Error::NotReviewer);
        }
        let mut claim = open_claim(&env, claim_id)?;
        if reason.len() == 0 {
            return Err(Error::ReasonRequired);
        }
        check_text(&reason)?;
        claim.status = Status::Denied;
        claim.decided_by = Some(reviewer.clone());
        claim.decided_at = env.ledger().timestamp();
        claim.note = reason.clone();
        save_claim(&env, &claim);
        ClaimDenied { claim_id, hanu_id: claim.hanu_id, reviewer, reason }.publish(&env);
        Ok(())
    }

    // --- Views ------------------------------------------------------------------------

    pub fn get_balance(env: Env, hanu_id: String) -> i128 {
        balance(&env, &hanu_id)
    }

    pub fn get_claim(env: Env, claim_id: u64) -> Option<Claim> {
        env.storage().persistent().get(&Key::Claim(claim_id))
    }

    pub fn get_claim_count(env: Env) -> u64 {
        env.storage().instance().get(&Key::ClaimCount).unwrap_or(0)
    }

    pub fn get_roles(env: Env) -> Roles {
        let s = env.storage().instance();
        Roles {
            admin: s.get(&Key::Admin).unwrap(),
            token: s.get(&Key::Token).unwrap(),
            agents: list(&env, &Key::Agents),
            reviewers: list(&env, &Key::Reviewers),
        }
    }

    pub fn get_clinics(env: Env) -> Map<Address, String> {
        clinics(&env)
    }
}

// --- Helpers -----------------------------------------------------------------------------

fn require_admin(env: &Env) -> Address {
    let admin: Address = env.storage().instance().get(&Key::Admin).unwrap();
    admin.require_auth();
    bump_instance(env);
    admin
}

fn token_address(env: &Env) -> Address {
    env.storage().instance().get(&Key::Token).unwrap()
}

fn list(env: &Env, key: &Key) -> Vec<Address> {
    env.storage().instance().get(key).unwrap_or(Vec::new(env))
}

fn add_to(env: &Env, key: &Key, account: &Address) {
    let mut items = list(env, key);
    if !items.contains(account) {
        items.push_back(account.clone());
        env.storage().instance().set(key, &items);
    }
}

fn remove_from(env: &Env, key: &Key, account: &Address) {
    let mut items = list(env, key);
    if let Some(i) = items.first_index_of(account) {
        items.remove(i);
        env.storage().instance().set(key, &items);
    }
}

fn clinics(env: &Env) -> Map<Address, String> {
    env.storage().instance().get(&Key::Clinics).unwrap_or(Map::new(env))
}

fn balance(env: &Env, hanu_id: &String) -> i128 {
    env.storage().persistent().get(&Key::Balance(hanu_id.clone())).unwrap_or(0)
}

fn set_balance(env: &Env, hanu_id: &String, amount: i128) {
    let key = Key::Balance(hanu_id.clone());
    env.storage().persistent().set(&key, &amount);
    env.storage().persistent().extend_ttl(&key, BUMP_THRESHOLD, BUMP_TO);
    bump_instance(env);
}

fn open_claim(env: &Env, claim_id: u64) -> Result<Claim, Error> {
    let claim: Claim = env
        .storage()
        .persistent()
        .get(&Key::Claim(claim_id))
        .ok_or(Error::NoSuchClaim)?;
    if claim.status != Status::Filed {
        return Err(Error::AlreadyDecided);
    }
    Ok(claim)
}

fn save_claim(env: &Env, claim: &Claim) {
    let key = Key::Claim(claim.id);
    env.storage().persistent().set(&key, claim);
    env.storage().persistent().extend_ttl(&key, BUMP_THRESHOLD, BUMP_TO);
    bump_instance(env);
}

fn bump_instance(env: &Env) {
    env.storage().instance().extend_ttl(BUMP_THRESHOLD, BUMP_TO);
}

fn check_hanu_id(hanu_id: &String) -> Result<(), Error> {
    if hanu_id.len() == 0 || hanu_id.len() > MAX_HANU_ID_LEN {
        return Err(Error::BadHanuId);
    }
    Ok(())
}

fn check_text(text: &String) -> Result<(), Error> {
    if text.len() > MAX_TEXT_LEN {
        return Err(Error::TextTooLong);
    }
    Ok(())
}
