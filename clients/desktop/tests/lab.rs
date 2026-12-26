//! Journeys of the window through the real server of the lab. They are ignored unless
//! `TURUL_TEST_LAB_URL` names a running lab.

mod desk;

use std::path::Path;
use std::sync::Arc;

use eframe::egui::Key;
use serde_json::json;
use turul_sdk::{Client, MemoryStore, Prompt, Server, Stop};
use turul_testkit::lab::{self, Lab, credential};
use turul_testkit::program::run;
use turul_testkit::trials;

use desk::{Desk, settings};

const WHY: &str = "Why may only staff cancel an order?";
const STAFF: &str = "Only an authenticated member of staff may cancel an order.";
const DEADLINE: &str = "What is the refund deadline?";

fn main() {
    run(trials!(
        lab::is_on();
        from_signing_in_to_signing_out_in_a_window,
        people_only_get_what_they_may_see_in_a_window,
        a_window_survives_an_outage,
    ));
}

/// Signs in like somebody who opened the window for the first time.
#[track_caller]
fn first_visit(lab: &Lab, address: &str, user: &str) -> Desk {
    let ca_file = lab.ca_file();
    // Forgets what this person has linked in other journeys.
    let server = Server::new(address, Some(Path::new(&ca_file))).expect("the lab has an address");
    let client = Client::new(server, Arc::new(MemoryStore::default()));
    let mut show = |prompt: &Prompt| lab.agree(&format!("{} {}", prompt.page, prompt.code), user);
    let signed_in = client.sign_in(&mut show, &Stop::default());
    signed_in.expect("somebody agreed");
    for account in client.accounts().expect("somebody is signed in") {
        if account.linked {
            client.unlink(account.name.raw()).expect("it was linked");
        }
    }

    let store = Arc::new(MemoryStore::default());
    let mut desk = Desk::open(settings(address, &ca_file, store));
    desk.click("Sign in");
    lab.agree(&desk.sees("Waiting"), user);
    desk.sees(&format!("{user} at {address}"));
    desk
}

/// Chooses the profile that reads everything, and links what it needs.
#[track_caller]
fn prepare(lab: &Lab, desk: &mut Desk, user: &str) {
    desk.click("Profile");
    desk.click("company");
    desk.click("Link them");
    lab.agree_until(user, || desk.texts(), |shown| shown.contains("Link aws"));
    for account in ["aws", "suppliers"] {
        desk.sees(&format!("Link {account}"));
        for value in credential(account, user).lines() {
            desk.types(value);
            desk.press(Key::Enter);
        }
    }
    desk.loses("left out");
}

/// Asks something as soon as the window has the field for it.
#[track_caller]
fn ask(desk: &mut Desk, question: &str) {
    desk.command(Key::N);
    desk.types(question);
    desk.press(Key::Enter);
}

/// Opens the source that has this in its line.
#[track_caller]
fn opens(desk: &mut Desk, source: &str) {
    let texts = desk.sees("Sources");
    let sources = texts.lines().skip_while(|line| *line != "Sources");
    let line = sources.skip(1).find(|line| line.contains(source));
    let line = line.unwrap_or_else(|| panic!("no {source} in:\n{texts}"));
    desk.click(line);
}

/// Nothing in the window may be a token. The ID of an access key is a name and may be seen.
#[track_caller]
fn tells_no_token(texts: &str) {
    for token in ["eyJ", "refresh.", "simulated-", "imap-token"] {
        assert!(!texts.contains(token), "{texts}");
    }
}

fn from_signing_in_to_signing_out_in_a_window() {
    let lab = Lab::start();
    let mut desk = first_visit(&lab, lab.url(), "alice");
    prepare(&lab, &mut desk, "alice");
    ask(&mut desk, WHY);
    tells_no_token(&desk.sees(STAFF));
    // The ticket names the customer, which the model never saw.
    opens(&mut desk, "SHOP-12 in tickets");
    tells_no_token(&desk.sees("Ilona Varga"));
    desk.press(Key::Escape);
    desk.sees(STAFF);
    for (part, text) in [
        (Key::Num2, "Shown to the model"),
        (Key::Num3, "as it was sent"),
        (Key::Num4, "claude-"),
    ] {
        desk.press(part);
        let texts = desk.sees(text);
        tells_no_token(&texts);
        assert!(!texts.contains("Varga"), "{texts}");
    }

    // A question that goes on from another one.
    ask(&mut desk, DEADLINE);
    desk.sees("30 days");
    desk.press(Key::F);
    desk.types("Why do we give them more than the law asks for?");
    desk.press(Key::Enter);
    desk.sees("Question 2 of 2");
    desk.sees("often come late");

    // Looking something up without the model.
    desk.command(Key::Num2);
    desk.sees("(github)");
    let before = lab.requests("^/anthropic").len();
    desk.types("SHOP-15");
    desk.press(Key::Enter);
    desk.sees("search SHOP-15");
    tells_no_token(&desk.sees("SHOP-15 in tickets"));
    assert_eq!(lab.requests("^/anthropic").len(), before);

    // Another question, which is stopped while the model thinks.
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 4}));
    ask(&mut desk, WHY);
    desk.sees("1 question running");
    desk.click("Stop");
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    desk.sees("cancelled");

    desk.click("Sign out");
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    let texts = desk.sees("You are not signed in");
    assert!(!texts.contains(WHY), "{texts}");
}

fn people_only_get_what_they_may_see_in_a_window() {
    let lab = Lab::start();
    let mut desk = first_visit(&lab, lab.url(), "eve");
    desk.sees("You may not use any profile.");
    desk.command(Key::Num3);
    desk.sees("no accounts for you");

    // The decision is in a mail that Bob did not get.
    let mut desk = first_visit(&lab, lab.url(), "bob");
    prepare(&lab, &mut desk, "bob");
    ask(&mut desk, DEADLINE);
    let texts = desk.sees("not decided yet");
    assert!(!texts.contains("30 days"), "{texts}");
    // Nor may he read this repository.
    desk.command(Key::Num2);
    desk.sees("(github)");
    desk.types("api.ts");
    desk.press(Key::Enter);
    desk.sees("search api.ts");
    desk.sees("storefront: ");

    let mut desk = first_visit(&lab, lab.url(), "alice");
    prepare(&lab, &mut desk, "alice");
    ask(&mut desk, WHY);
    desk.sees(STAFF);
    lab.grant("somebody-else");
    // What was visible a moment ago is gone with the next answer.
    desk.press(Key::F5);
    desk.loses(STAFF);
    desk.press(Key::Escape);
    let texts = desk.sees("(title withheld)");
    assert!(!texts.contains(WHY), "{texts}");
}

fn a_window_survives_an_outage() {
    let lab = Lab::start();
    let relay = lab.relay();
    let mut desk = first_visit(&lab, &relay.url, "alice");
    prepare(&lab, &mut desk, "alice");
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 3}));
    ask(&mut desk, WHY);
    desk.sees("1 question running");
    relay.cut();
    desk.sees("Not up to date");
    // The window still answers while the server does not.
    desk.command(Key::Num2);
    desk.sees("Look something up");
    desk.command(Key::Num1);
    desk.sees("Stop");
    relay.mend();
    desk.sees(STAFF);
    desk.loses("Not up to date");
}
