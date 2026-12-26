//! Signing in and out, and the choice of a server.

use std::sync::Arc;

use eframe::egui::Key;
use turul_desktop::Settings;
use turul_sdk::MemoryStore;
use turul_testkit::turul::Consent;
use turul_testkit::{Answer, Scratch, Turul};

use crate::desk::{Desk, settings};
use crate::{ASKED, desk, open, sign_in, signed_in};

#[test]
fn signing_in_needs_no_mouse() {
    let (turul, mut desk) = desk();
    turul.world().consent = Consent::Wait;
    desk.sees("You are not signed in to http://127.0.0.1");
    assert_eq!(desk.focused(), "Sign in");
    desk.press(Key::Enter);
    let texts = desk.sees("WDJB-MJHT");
    assert!(texts.contains("/login/approve\n"), "{texts}");
    assert_eq!(desk.focused(), "Open the page here");
    desk.click("Copy the code");
    desk.sees("The code has been copied.");
    assert_eq!(desk.copied, "WDJB-MJHT");
    desk.click("Copy the address");
    assert!(desk.copied.ends_with("/login/approve"), "{}", desk.copied);
    desk.press(Key::Escape);
    desk.loses("WDJB-MJHT");

    turul.world().consent = Consent::Agree;
    desk.click("Sign in");
    desk.sees("alice at http://127.0.0.1");
    desk.sees(ASKED);
    // Whoever has signed in wants to ask something.
    desk.until("the field", |_| true);
    assert_eq!(desk.focused(), "Question");
}

#[test]
fn a_refused_sign_in_says_so() {
    let (turul, mut desk) = desk();
    turul.world().consent = Consent::Refuse;
    desk.click("Sign in");
    desk.sees("refused");
    desk.click("Close this message");
    desk.loses("refused");
    desk.sees("You are not signed in");
}

#[test]
fn a_typed_token_is_never_shown() {
    let turul = Turul::start();
    turul.world().by_token = true;
    turul.world().allow("handed-out");
    let mut desk = open(&turul);
    desk.sees("the token that its administrator gave you");
    desk.types("wrong-token");
    assert!(!desk.texts().contains("wrong"));
    desk.press(Key::Enter);
    desk.sees("is not valid");
    desk.fill(
        "Paste the token that its administrator gave you.",
        "handed-out",
    );
    assert!(!desk.texts().contains("handed"));
    desk.press(Key::Enter);
    let texts = desk.sees(ASKED);
    assert!(!texts.contains("handed"), "{texts}");
}

#[test]
fn signing_out_is_asked_about() {
    let (_turul, mut desk) = signed_in();
    desk.click_about("alice at http://127.0.0.1");
    desk.click("Sign out");
    desk.sees("Are you sure?");
    // The careful answer has the focus.
    assert_eq!(desk.focused(), "No");
    desk.press(Key::Enter);
    desk.loses("Are you sure?");
    desk.command(Key::K);
    desk.types("sign out");
    desk.press(Key::Enter);
    desk.sees("Are you sure?");
    desk.click("Yes");
    desk.sees("You have signed out.");
    let texts = desk.sees("You are not signed in");
    assert!(!texts.contains(ASKED), "{texts}");
}

#[test]
fn a_session_that_ended_elsewhere_leads_back_to_the_sign_in() {
    let (turul, mut desk) = signed_in();
    desk.types("half a question");
    turul.world().end_sign_ins(true);
    desk.press(Key::F5);
    let texts = desk.sees("You are not signed in");
    assert!(!texts.contains(ASKED), "{texts}");
    assert!(!texts.contains("half a question"), "{texts}");
    // Keys for a window that is not there do nothing.
    for key in [Key::N, Key::K, Key::B, Key::Num2, Key::Num3, Key::Comma] {
        desk.command(key);
    }
    let texts = desk.texts();
    assert!(texts.contains("You are not signed in"), "{texts}");
    desk.click("Sign in");
    desk.sees(ASKED);
}

// --- the server ------------------------------------------------------------------------

#[test]
fn the_window_asks_for_a_server_and_remembers_it() {
    let turul = Turul::start();
    let scratch = Scratch::new("remembered");
    let memory = scratch.path().join("state").join("desktop.json");
    let store = Arc::new(MemoryStore::default());
    let start = || {
        let store = store.clone();
        Desk::open(Settings {
            server: None,
            memory: Some(memory.clone()),
            open_store: Box::new(move || Ok(store.clone())),
        })
    };
    let mut desk = start();
    desk.sees("Server address");
    assert_eq!(desk.focused(), "Server address");
    desk.press(Key::Enter);
    desk.sees("Write the address");
    desk.types("http://turul.example");
    desk.click("Connect");
    desk.sees("https");
    assert!(!memory.exists());
    desk.fill("Server address", turul.url());
    desk.press(Key::Enter);
    sign_in(&mut desk);
    let remembered = std::fs::read_to_string(&memory).unwrap();
    assert!(remembered.contains(turul.url()));
    assert!(!remembered.contains("token"), "{remembered}");
    drop(desk);

    let mut desk = start();
    desk.sees("alice at http://127.0.0.1");
    desk.click_about("alice at http://127.0.0.1");
    desk.click("Other server");
    let texts = desk.sees("Server address");
    assert!(texts.contains(turul.url()), "{texts}");
    // Who only wanted to look comes back to where they were, and is still signed in.
    desk.press(Key::Escape);
    desk.sees(ASKED);
}

#[test]
fn a_certificate_that_is_not_there_is_named() {
    let settings = Settings {
        server: None,
        memory: None,
        open_store: Box::new(|| Ok(Arc::new(MemoryStore::default()))),
    };
    let mut desk = Desk::open(settings);
    desk.fill("Server address", "https://turul.example");
    desk.fill("Certificate file", "nowhere.pem");
    desk.click("Connect");
    let texts = desk.sees("nowhere.pem");
    assert!(texts.contains("Server address"), "{texts}");
    desk.sees("annot");
}

#[test]
fn a_keyring_that_does_not_open_is_not_a_crash() {
    let settings = Settings {
        open_store: Box::new(|| Err(turul_sdk::Error::local("the keyring is locked"))),
        ..settings(
            "https://turul.example",
            "",
            Arc::new(MemoryStore::default()),
        )
    };
    let mut desk = Desk::open(settings);
    desk.sees("The keyring is locked.");
    desk.sees("https://turul.example");
}

#[test]
fn what_is_known_stays_while_the_server_is_away() {
    let (turul, mut desk) = signed_in();
    turul.world().answer("GET /v1/questions", Answer::hang_up());
    desk.press(Key::F5);
    let texts = desk.sees("Not up to date.");
    assert!(texts.contains(ASKED), "{texts}");
    turul.world().instead.clear();
    desk.click("Try again");
    desk.loses("Not up to date.");
}

#[test]
fn a_server_that_is_not_there_can_be_tried_again() {
    let port = {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.local_addr().unwrap().port()
    };
    let address = format!("http://127.0.0.1:{port}");
    let store = Arc::new(MemoryStore::default());
    store_session(&store, &address);
    let mut desk = Desk::open(settings(&address, "", store));
    desk.sees("Try again");
    desk.press(Key::Enter);
    desk.sees("Try again");
    // The other way out is another server.
    desk.click("Other server");
    desk.sees("Server address");
    desk.click("Back");
    desk.sees("Try again");
}

/// Makes the program believe that it has signed in to a server.
fn store_session(store: &MemoryStore, address: &str) {
    use turul_sdk::tokens::{Session, TokenStore};
    let session = Session {
        access_token: turul_sdk::Secret::new("some-token"),
        expires_at: None,
        renewal: None,
    };
    let server = turul_sdk::Server::new(address, None).unwrap();
    store.save(server.origin(), &session).unwrap();
}
