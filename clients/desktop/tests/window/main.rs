//! The whole window against a pretend server.

#[path = "../desk/mod.rs"]
mod desk;

mod accounts;
mod answers;
mod asking;
mod gate;
mod looking;
mod shell;

use std::sync::Arc;

use serde_json::Value;
use turul_sdk::MemoryStore;
use turul_testkit::Turul;
use turul_testkit::questions::EXAMPLES;

use desk::{Desk, settings};

/// A question that is in the history from the start, and the one that followed it.
const ASKED: &str = "Who may cancel an order?";
const THEN: &str = "And who decided that?";
const STAFF: &str = "Only staff may cancel an order.";
const NOTHING: &str = "No source says who decided it.";

fn open(turul: &Turul) -> Desk {
    let store = Arc::new(MemoryStore::default());
    Desk::open(settings(turul.url(), "", store))
}

fn desk() -> (Turul, Desk) {
    let turul = Turul::start();
    let desk = open(&turul);
    (turul, desk)
}

/// Signs in, and waits until everything of the first screen is there.
fn sign_in(desk: &mut Desk) {
    desk.click("Sign in");
    desk.sees(ASKED);
    desk.sees(EXAMPLES[0]);
}

fn signed_in() -> (Turul, Desk) {
    let (turul, mut desk) = desk();
    sign_in(&mut desk);
    (turul, desk)
}

/// Opens the conversation of two questions, which is at its end then.
fn answered() -> (Turul, Desk) {
    let (turul, mut desk) = signed_in();
    desk.click_row(ASKED);
    desk.sees(STAFF);
    desk.sees(NOTHING);
    // The names come a moment later.
    desk.sees("Ilona Varga");
    (turul, desk)
}

/// The questions that were sent, the first one first.
fn posts(turul: &Turul) -> Vec<Value> {
    let asked = turul.stub.asked("/v1/questions");
    let posts = asked.iter().filter(|call| call.method == "POST");
    posts.map(|call| call.json()).collect()
}

/// What was looked up, the first thing first.
fn lookups(turul: &Turul) -> Vec<Value> {
    let asked = turul.stub.asked("/v1/lookups");
    asked
        .iter()
        .map(|call| call.json()["lookup"].clone())
        .collect()
}
