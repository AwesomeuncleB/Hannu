#![cfg(test)]
extern crate std;

use super::*;
use soroban_sdk::testutils::{Address as _, AuthorizedFunction, Events as _};
use soroban_sdk::token::{StellarAssetClient, TokenClient};
use soroban_sdk::{vec, Event, Symbol};

const DOLLAR: i128 = 10_000_000; // the stablecoin has 7 decimals

struct Setup<'a> {
    env: Env,
    vault: HanuVaultClient<'a>,
    vault_id: Address,
    token: TokenClient<'a>,
    admin: Address,
    agent: Address,
    reviewer: Address,
    clinic: Address,
    family: Address,
}

fn setup<'a>() -> Setup<'a> {
    let env = Env::default();
    env.mock_all_auths();
    let issuer = Address::generate(&env);
    let sac = env.register_stellar_asset_contract_v2(issuer);
    let admin = Address::generate(&env);
    let vault_id = env.register(HanuVault, (admin.clone(), sac.address()));
    let vault = HanuVaultClient::new(&env, &vault_id);
    let (agent, reviewer, clinic, family) = (
        Address::generate(&env),
        Address::generate(&env),
        Address::generate(&env),
        Address::generate(&env),
    );
    vault.add_agent(&agent);
    vault.add_reviewer(&reviewer);
    vault.add_clinic(&clinic, &s(&env, "Sabon Gari Family Clinic"));
    StellarAssetClient::new(&env, &sac.address()).mint(&family, &(100 * DOLLAR));
    let token = TokenClient::new(&env, &sac.address());
    Setup { env, vault, vault_id, token, admin, agent, reviewer, clinic, family }
}

fn s(env: &Env, text: &str) -> String {
    String::from_str(env, text)
}

fn sha(env: &Env) -> BytesN<32> {
    BytesN::from_array(env, &[7u8; 32])
}

fn file(t: &Setup, amount: i128) -> u64 {
    t.vault.file_claim(
        &t.agent,
        &s(&t.env, "HN-4821-0937"),
        &amount,
        &Some(t.clinic.clone()),
        &sha(&t.env),
        &s(&t.env, "2026-11-11.1"),
        &Vec::new(&t.env),
    )
}

#[test]
fn deposit_then_approved_claim_pays_the_clinic() {
    let t = setup();
    let id = s(&t.env, "HN-4821-0937");
    assert_eq!(t.vault.deposit(&t.family, &id, &(28 * DOLLAR)), 28 * DOLLAR);
    assert_eq!(t.token.balance(&t.vault_id), 28 * DOLLAR);

    let claim_id = file(&t, 5 * DOLLAR);
    assert_eq!(claim_id, 0);
    // Filing moves no money.
    assert_eq!(t.vault.get_balance(&id), 28 * DOLLAR);
    assert_eq!(t.token.balance(&t.clinic), 0);

    t.vault.approve(&t.reviewer, &claim_id, &(5 * DOLLAR), &t.clinic, &s(&t.env, ""));
    assert_eq!(t.vault.get_balance(&id), 23 * DOLLAR);
    assert_eq!(t.token.balance(&t.clinic), 5 * DOLLAR);
    assert_eq!(t.token.balance(&t.vault_id), 23 * DOLLAR);

    let claim = t.vault.get_claim(&claim_id).unwrap();
    assert_eq!(claim.status, Status::Paid);
    assert_eq!(claim.paid, 5 * DOLLAR);
    assert_eq!(claim.decided_by, Some(t.reviewer.clone()));
    assert_eq!(claim.paid_to, Some(t.clinic.clone()));
}

#[test]
fn approve_needs_the_reviewers_signature() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    t.vault.approve(&t.reviewer, &claim_id, &(2 * DOLLAR), &t.clinic, &s(&t.env, ""));
    let auths = t.env.auths();
    assert_eq!(auths.len(), 1);
    let (signer, invocation) = &auths[0];
    assert_eq!(signer, &t.reviewer);
    match &invocation.function {
        AuthorizedFunction::Contract((contract, name, _)) => {
            assert_eq!(contract, &t.vault_id);
            assert_eq!(name, &Symbol::new(&t.env, "approve"));
        }
        _ => panic!("expected a contract call"),
    }
}

#[test]
fn an_agent_cannot_approve_or_deny() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    let paid = t.vault.try_approve(&t.agent, &claim_id, &(2 * DOLLAR), &t.agent, &s(&t.env, ""));
    assert_eq!(paid, Err(Ok(Error::NotReviewer)));
    let denied = t.vault.try_deny(&t.agent, &claim_id, &s(&t.env, "no"));
    assert_eq!(denied, Err(Ok(Error::NotReviewer)));
    assert_eq!(t.token.balance(&t.agent), 0);
}

#[test]
fn only_agents_can_file() {
    let t = setup();
    let filed = t.vault.try_file_claim(
        &t.reviewer,
        &s(&t.env, "HN-4821-0937"),
        &DOLLAR,
        &None,
        &sha(&t.env),
        &s(&t.env, "2026-11-11.1"),
        &Vec::new(&t.env),
    );
    assert_eq!(filed, Err(Ok(Error::NotAgent)));
    assert_eq!(t.vault.get_claim_count(), 0);
}

#[test]
fn money_only_goes_to_registered_clinics() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    let stranger = Address::generate(&t.env);
    let paid = t.vault.try_approve(&t.reviewer, &claim_id, &(2 * DOLLAR), &stranger, &s(&t.env, ""));
    assert_eq!(paid, Err(Ok(Error::UnknownClinic)));
    assert_eq!(t.token.balance(&stranger), 0);
}

#[test]
fn cannot_pay_more_than_the_balance() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-1107-5520"), &(4 * DOLLAR));
    let claim_id = t.vault.file_claim(
        &t.agent,
        &s(&t.env, "HN-1107-5520"),
        &(6 * DOLLAR),
        &None,
        &sha(&t.env),
        &s(&t.env, "2026-11-11.1"),
        &vec![&t.env, s(&t.env, "Bill is more than the balance")],
    );
    let too_much = t.vault.try_approve(&t.reviewer, &claim_id, &(6 * DOLLAR), &t.clinic, &s(&t.env, ""));
    assert_eq!(too_much, Err(Ok(Error::InsufficientBalance)));
    // Paying part of it needs a note, then works.
    let no_note = t.vault.try_approve(&t.reviewer, &claim_id, &(4 * DOLLAR), &t.clinic, &s(&t.env, ""));
    assert_eq!(no_note, Err(Ok(Error::NoteRequired)));
    t.vault.approve(&t.reviewer, &claim_id, &(4 * DOLLAR), &t.clinic, &s(&t.env, "Member pays the rest"));
    assert_eq!(t.vault.get_balance(&s(&t.env, "HN-1107-5520")), 0);
    assert_eq!(t.token.balance(&t.clinic), 4 * DOLLAR);
}

#[test]
fn a_denial_needs_a_reason_and_moves_no_money() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    assert_eq!(t.vault.try_deny(&t.reviewer, &claim_id, &s(&t.env, "")), Err(Ok(Error::ReasonRequired)));
    t.vault.deny(&t.reviewer, &claim_id, &s(&t.env, "This clinic is not a Hanu partner"));
    let claim = t.vault.get_claim(&claim_id).unwrap();
    assert_eq!(claim.status, Status::Denied);
    assert_eq!(claim.note, s(&t.env, "This clinic is not a Hanu partner"));
    assert_eq!(t.vault.get_balance(&s(&t.env, "HN-4821-0937")), 10 * DOLLAR);
}

#[test]
fn a_claim_is_decided_once() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    t.vault.approve(&t.reviewer, &claim_id, &(2 * DOLLAR), &t.clinic, &s(&t.env, ""));
    let again = t.vault.try_approve(&t.reviewer, &claim_id, &(2 * DOLLAR), &t.clinic, &s(&t.env, ""));
    assert_eq!(again, Err(Ok(Error::AlreadyDecided)));
    assert_eq!(t.vault.try_deny(&t.reviewer, &claim_id, &s(&t.env, "late")), Err(Ok(Error::AlreadyDecided)));
    assert_eq!(t.vault.try_deny(&t.reviewer, &99, &s(&t.env, "no")), Err(Ok(Error::NoSuchClaim)));
    assert_eq!(t.token.balance(&t.clinic), 2 * DOLLAR);
}

#[test]
fn roles_cannot_be_combined() {
    let t = setup();
    assert_eq!(t.vault.try_add_reviewer(&t.agent), Err(Ok(Error::RoleConflict)));
    assert_eq!(t.vault.try_add_agent(&t.reviewer), Err(Ok(Error::RoleConflict)));
    assert_eq!(t.vault.try_add_agent(&t.admin), Err(Ok(Error::RoleConflict)));
    assert_eq!(t.vault.try_add_reviewer(&t.admin), Err(Ok(Error::RoleConflict)));
    let roles = t.vault.get_roles();
    assert_eq!(roles.agents, vec![&t.env, t.agent.clone()]);
    assert_eq!(roles.reviewers, vec![&t.env, t.reviewer.clone()]);
}

#[test]
fn a_removed_reviewer_cannot_pay() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    t.vault.remove_reviewer(&t.reviewer);
    let paid = t.vault.try_approve(&t.reviewer, &claim_id, &(2 * DOLLAR), &t.clinic, &s(&t.env, ""));
    assert_eq!(paid, Err(Ok(Error::NotReviewer)));
}

#[test]
fn admin_changes_need_the_admins_signature() {
    let t = setup();
    let newcomer = Address::generate(&t.env);
    t.vault.add_agent(&newcomer);
    let (signer, _) = &t.env.auths()[0];
    assert_eq!(signer, &t.admin);
}

#[test]
#[should_panic]
fn nothing_happens_without_signatures() {
    let env = Env::default(); // no mocked auths
    let issuer = Address::generate(&env);
    let sac = env.register_stellar_asset_contract_v2(issuer);
    let admin = Address::generate(&env);
    let vault = HanuVaultClient::new(&env, &env.register(HanuVault, (admin, sac.address())));
    vault.add_agent(&Address::generate(&env));
}

#[test]
fn bad_input_is_refused() {
    let t = setup();
    assert_eq!(t.vault.try_deposit(&t.family, &s(&t.env, "HN-4821-0937"), &0), Err(Ok(Error::BadAmount)));
    assert_eq!(t.vault.try_deposit(&t.family, &s(&t.env, ""), &DOLLAR), Err(Ok(Error::BadHanuId)));
    let filed = t.vault.try_file_claim(
        &t.agent,
        &s(&t.env, "HN-4821-0937"),
        &-1,
        &None,
        &sha(&t.env),
        &s(&t.env, "2026-11-11.1"),
        &Vec::new(&t.env),
    );
    assert_eq!(filed, Err(Ok(Error::BadAmount)));
}

#[test]
fn every_step_emits_an_event() {
    let t = setup();
    t.vault.deposit(&t.family, &s(&t.env, "HN-4821-0937"), &(10 * DOLLAR));
    let claim_id = file(&t, 2 * DOLLAR);
    let filed = t.env.events().all().filter_by_contract(&t.vault_id);
    assert_eq!(filed.events().len(), 1);
    t.vault.approve(&t.reviewer, &claim_id, &(2 * DOLLAR), &t.clinic, &s(&t.env, ""));
    let expected = ClaimPaid {
        claim_id,
        hanu_id: s(&t.env, "HN-4821-0937"),
        amount: 2 * DOLLAR,
        clinic: t.clinic.clone(),
        reviewer: t.reviewer.clone(),
    };
    let last = t.env.events().all().filter_by_contract(&t.vault_id);
    assert_eq!(last.events().to_vec(), std::vec![expected.to_xdr(&t.env, &t.vault_id)]);
}
