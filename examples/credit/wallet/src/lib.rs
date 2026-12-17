//! One active reservation per account. Revision acts as a single-use request key.
pub struct Account {
    limit: u32,
    unspent: u32,
    held: u32,
    revision: u32,
}

pub fn open(limit: u32) -> Account {
    Account {
        limit,
        unspent: limit,
        held: 0,
        revision: 0,
    }
}

#[core_contracts::entry(reserve)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(account)))]
pub fn reserve(account: &mut Account, expected: u32, value: u32) -> Result<(), u8> {
    let next = amount::advance(account.revision, expected)?;
    if value == 0 {
        return Err(2);
    }
    if account.held != 0 {
        return Err(3);
    }
    if value > account.unspent {
        return Err(4);
    }
    account.held = value;
    account.revision = next;
    Ok(())
}

#[core_contracts::entry(commit)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(account)))]
pub fn commit(account: &mut Account, expected: u32, value: u32) -> Result<(), u8> {
    let next = amount::advance(account.revision, expected)?;
    if value == 0 {
        return Err(2);
    }
    if value > account.held {
        return Err(4);
    }
    let remaining = amount::debit(account.unspent, value)?;
    let held = account.held - value;
    account.held = held;
    account.unspent = remaining;
    account.revision = next;
    Ok(())
}

#[core_contracts::entry(cancel)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(account)))]
pub fn cancel(account: &mut Account, expected: u32) -> Result<(), u8> {
    let next = amount::advance(account.revision, expected)?;
    if account.held == 0 {
        return Err(3);
    }

    account.held = 0;
    account.revision = next;
    Ok(())
}

/// Audit a signed journal without accessing the account under test.
pub fn net(entries: &[i64]) -> Option<i64> {
    entries.iter().try_fold(0i64, |a, &n| a.checked_add(n))
}

/// Unspent includes the reserved balance. Validate snapshots before use.
#[core_contracts::contract(no_alloc, no_panic)]
pub fn available(account: &mut Account) -> Result<u32, u8> {
    amount::debit(account.unspent, account.held)
}
#[core_contracts::contract(no_alloc, no_panic)]
pub fn committed(account: &mut Account) -> Result<u32, u8> {
    amount::debit(account.limit, account.unspent)
}

/// Reserve and post together, including an optimistic revision and the rollback path.
#[core_contracts::entry(post)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(account)))]
pub fn post(account: &mut Account, expected: u32, limit: u32, charge: u32) -> Result<(), u8> {
    reserve(account, expected, limit)?;
    let ticket = account.revision;
    match commit(account, ticket, charge) {
        Ok(()) => Ok(()),
        Err(e) => {
            account.held = 0;
            account.revision = expected;
            Err(e)
        }
    }
}

/// A separate administrative top-up has no proof for variable offsets yet.
pub fn top_up(account: &mut Account, delta: u32) -> Result<(), u8> {
    let limit = account.limit.checked_add(delta).ok_or(5)?;
    let remaining = account.unspent.checked_add(delta).ok_or(5)?;
    let revision = account.revision.checked_add(1).ok_or(5)?;
    account.limit = limit;
    account.unspent = remaining;
    account.revision = revision;
    Ok(())
}

pub fn snapshot(account: &Account) -> [u32; 4] {
    [
        account.limit,
        account.unspent,
        account.held,
        account.revision,
    ]
}
