enum State {
    Open,
    Closed,
}

#[core_contracts::contract(resource(state = state, initial = Open, terminal(Closed)))]
pub struct Ticket {
    state: State,
}

#[core_contracts::contract(must_consume(ticket))]
pub fn run(mut ticket: Ticket) {
    ticket.state = State::Closed;
    drop(ticket);
}
