//! Journeys of the window through the real server of the lab. They are ignored unless
//! `TURUL_TEST_LAB_URL` names a running lab.

mod desk;

use std::path::Path;
use std::sync::Arc;

use eframe::egui::Key;
use serde_json::json;
use turul_sdk::{Client, MemoryStore, Prompt, Server, Stop};
use turul_testkit::lab::{self, Lab};
use turul_testkit::program::run;
use turul_testkit::trials;

use desk::{Desk, settings};

fn main() {
    run(trials!(
        lab::is_on();
        from_signing_in_to_signing_out_in_a_window,
        uncommitted_work_is_sent_from_a_window,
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

/// Opens the form for this profile and links what it needs.
#[track_caller]
fn prepare(lab: &Lab, desk: &mut Desk, user: &str, profile: &str) {
    desk.command(Key::N);
    desk.sees("Link them");
    if profile != "backend" {
        desk.click("Profile");
        desk.click(profile);
    }
    desk.click("Link them");
    lab.agree_until(
        user,
        || desk.texts(),
        |shown| !shown.contains("/approve") && !shown.contains("Link them"),
    );
}

/// Nothing in the window may be a token.
#[track_caller]
fn tells_no_token(texts: &str) {
    for token in ["eyJ", "refresh.", "sim-", "simulated-"] {
        assert!(!texts.contains(token), "{texts}");
    }
}

fn from_signing_in_to_signing_out_in_a_window() {
    let lab = Lab::start();
    let mut desk = first_visit(&lab, lab.url(), "alice");
    prepare(&lab, &mut desk, "alice", "backend");
    desk.fill("Change", "102");
    desk.fill("Tickets", "SHOP-12");
    desk.press(Key::Enter);
    desk.sees("Let customers cancel from the confirmation mail");
    desk.sees("2 findings");
    for (part, text) in [
        (Key::Num2, "authorization_removed"),
        (Key::Num3, "SHOP-12"),
        (Key::Num4, "[Authorize]"),
        (Key::Num5, "12 nodes"),
        (Key::Num6, "no names, paths or source"),
        (Key::Num7, "claude-"),
    ] {
        desk.press(part);
        tells_no_token(&desk.sees(text));
    }

    // Another review, which is stopped while the model thinks.
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 4}));
    desk.command(Key::N);
    desk.fill("Change", "102");
    desk.press(Key::Enter);
    desk.sees("1 review running");
    desk.press(Key::Num2);
    desk.sees("The review has not finished yet.");
    desk.press(Key::X);
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    desk.sees("cancelled");
    desk.press(Key::Escape);
    desk.sees("2 findings");

    desk.click("Sign out");
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    let texts = desk.sees("You are not signed in");
    assert!(!texts.contains("2 findings"), "{texts}");
}

fn uncommitted_work_is_sent_from_a_window() {
    let lab = Lab::start();
    let mut desk = first_visit(&lab, lab.url(), "alice");
    prepare(&lab, &mut desk, "alice", "rules-only");
    let repository = lab::shop();
    let edited = lab::shop_file("change-102/files/src/OrdersController.cs");
    repository.write("src/OrdersController.cs", edited);
    repository.write("src/Refund.cs", "public class Refund { }\n");
    desk.fill("Change", "main..main");
    desk.click("send my uncommitted work");
    desk.fill("Local repository", &repository.path().display().to_string());
    desk.press(Key::Tab);
    desk.sees("added    src/Refund.cs");
    desk.click("Ask for the review");
    desk.sees("1 finding");
    desk.press(Key::Num4);
    desk.sees("[Authorize]");
    desk.press(Key::N);
    desk.sees("public class Refund");
}

fn people_only_get_what_they_may_see_in_a_window() {
    let lab = Lab::start();
    let mut desk = first_visit(&lab, lab.url(), "eve");
    desk.command(Key::Num3);
    desk.sees("no accounts for you");
    desk.command(Key::N);
    desk.sees("You may not use any profile.");

    let mut desk = first_visit(&lab, lab.url(), "bob");
    prepare(&lab, &mut desk, "bob", "rules-only");
    desk.fill("Change", "101");
    desk.press(Key::Enter);
    desk.sees("failed: storefront");

    let mut desk = first_visit(&lab, lab.url(), "alice");
    desk.command(Key::N);
    desk.sees("Link them");
    desk.fill("Change", "102");
    desk.press(Key::Enter);
    desk.sees("Link an account for orders");
    prepare(&lab, &mut desk, "alice", "rules-only");
    desk.fill("Change", "102");
    desk.press(Key::Enter);
    desk.sees("1 finding");
    desk.press(Key::Num4);
    desk.sees("[Authorize]");
    lab.grant("somebody-else");
    // What was visible a moment ago is gone with the next answer.
    desk.press(Key::F5);
    desk.loses("[Authorize]");
    desk.press(Key::Escape);
    desk.sees("(title withheld)");
}

fn a_window_survives_an_outage() {
    let lab = Lab::start();
    let relay = lab.relay();
    let mut desk = first_visit(&lab, &relay.url, "alice");
    prepare(&lab, &mut desk, "alice", "backend");
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 3}));
    desk.fill("Change", "102");
    desk.press(Key::Enter);
    desk.sees("change 102");
    relay.cut();
    desk.sees("Not up to date");
    // The window still answers while the server does not.
    desk.command(Key::N);
    desk.sees("Related changes");
    desk.command(Key::Num1);
    relay.mend();
    desk.sees("2 findings");
}
