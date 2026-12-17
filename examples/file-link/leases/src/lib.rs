//! Single-use capabilities created by the owner of the two live handles.
enum Phase {
    Borrowed,
    Released,
}
#[core_contracts::contract(resource(state = phase, initial = Borrowed, terminal(Released)))]
pub struct FileLoan {
    phase: Phase,
}
#[core_contracts::contract(resource(state = phase, initial = Borrowed, terminal(Released)))]
pub struct LinkLoan {
    phase: Phase,
}

pub fn borrow_file() -> FileLoan {
    FileLoan {
        phase: Phase::Borrowed,
    }
}
pub fn borrow_link() -> LinkLoan {
    LinkLoan {
        phase: Phase::Borrowed,
    }
}

/// The host interprets 1 as close transport and 2 as return file.
pub struct Plan {
    pub first: u8,
    pub second: u8,
    pub extra: u8,
}
pub fn fresh() -> Plan {
    Plan {
        first: 0,
        second: 0,
        extra: 0,
    }
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn record(plan: &mut Plan, action: u8) {
    if plan.first == 0 {
        plan.first = action;
    } else if plan.second == 0 {
        plan.second = action;
    } else {
        plan.extra = action;
    }
}

#[core_contracts::contract(no_alloc, no_panic, must_consume(file))]
pub fn release_file(mut file: FileLoan, plan: &mut Plan) {
    file.phase = Phase::Released;
    record(plan, 2);
    let _closed = file;
}
#[core_contracts::contract(no_alloc, no_panic, must_consume(link))]
pub fn release_link(mut link: LinkLoan, plan: &mut Plan) {
    link.phase = Phase::Released;
    record(plan, 1);
    let _closed = link;
}
