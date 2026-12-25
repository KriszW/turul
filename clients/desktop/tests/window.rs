//! The whole window against a pretend server.

mod desk;

use std::sync::Arc;

use eframe::egui::Key;
use turul_desktop::Settings;
use turul_sdk::MemoryStore;
use turul_testkit::turul::{Consent, FINISHED, Outcome};
use turul_testkit::{Answer, Repository, Request, Scratch, Turul};

use desk::{Desk, settings};

fn desk() -> (Turul, Desk) {
    let turul = Turul::start();
    let store = Arc::new(MemoryStore::default());
    let desk = Desk::open(settings(turul.url(), "", store));
    (turul, desk)
}

fn signed_in() -> (Turul, Desk) {
    let (turul, mut desk) = desk();
    desk.click("Sign in");
    desk.sees("6f1c0d52");
    (turul, desk)
}

/// Opens the finished review.
fn reviewed() -> (Turul, Desk) {
    let (turul, mut desk) = signed_in();
    desk.press(Key::Enter);
    desk.sees("2 findings, 4 gaps in what was looked at");
    (turul, desk)
}

fn posts(turul: &Turul) -> Vec<Request> {
    let asked = turul.stub.asked("/v1/reviews");
    let posts = asked.into_iter().filter(|call| call.method == "POST");
    posts.collect()
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_the_page_and_the_code() {
    let (turul, mut desk) = desk();
    turul.world().consent = Consent::Wait;
    desk.sees("You are not signed in to http://127.0.0.1");
    // The keyboard is enough: the button has the focus.
    assert_eq!(desk.focused(), "Sign in");
    desk.press(Key::Enter);
    let texts = desk.sees("WDJB-MJHT");
    assert!(texts.contains("/login/approve\n"), "{texts}");
    assert_eq!(desk.focused(), "Open the page here");
    desk.press(Key::Escape);
    desk.loses("WDJB-MJHT");

    turul.world().consent = Consent::Agree;
    desk.click("Sign in");
    desk.sees("alice at http://127.0.0.1");
    desk.sees("6f1c0d52");
}

#[test]
fn a_refused_sign_in_says_so() {
    let (turul, mut desk) = desk();
    turul.world().consent = Consent::Refuse;
    desk.click("Sign in");
    desk.sees("refused");
    desk.click("OK close this message");
    desk.loses("refused");
    desk.sees("You are not signed in");
}

#[test]
fn a_typed_token_is_never_shown() {
    let (turul, mut desk) = {
        let turul = Turul::start();
        turul.world().by_token = true;
        turul.world().allow("handed-out");
        let store = Arc::new(MemoryStore::default());
        let desk = Desk::open(settings(turul.url(), "", store));
        (turul, desk)
    };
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
    desk.sees("6f1c0d52");
    drop(turul);
}

#[test]
fn signing_out_is_asked_about() {
    let (_turul, mut desk) = signed_in();
    desk.click("Sign out");
    desk.sees("Are you sure?");
    // The careful answer has the focus.
    assert_eq!(desk.focused(), "No");
    desk.press(Key::Enter);
    desk.loses("Are you sure?");
    desk.click("Sign out");
    desk.press(Key::Y);
    desk.sees("You have signed out.");
    desk.sees("You are not signed in");
}

#[test]
fn a_session_that_ended_elsewhere_leads_back_to_the_sign_in() {
    let (turul, mut desk) = signed_in();
    turul.world().end_sign_ins(true);
    desk.press(Key::F5);
    let texts = desk.sees("You are not signed in");
    assert!(!texts.contains("6f1c0d52"), "{texts}");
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
    desk.sees("Which Turul server do you use?");
    assert_eq!(desk.focused(), "Server address");
    desk.press(Key::Enter);
    desk.sees("Write the address");
    desk.types("http://turul.example");
    desk.click("Connect");
    desk.sees("https");
    assert!(!memory.exists());
    desk.fill("Server address", turul.url());
    desk.press(Key::Enter);
    desk.click("Sign in");
    desk.sees("6f1c0d52");
    let remembered = std::fs::read_to_string(&memory).unwrap();
    assert!(remembered.contains(turul.url()));
    assert!(!remembered.contains("token"), "{remembered}");
    drop(desk);

    let mut desk = start();
    desk.sees("alice at http://127.0.0.1");
    desk.click("Sign out");
    desk.press(Key::Y);
    desk.click("Other server");
    let texts = desk.sees("Which Turul server do you use?");
    assert!(texts.contains(turul.url()), "{texts}");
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
fn a_server_that_is_away_can_be_tried_again() {
    let store = Arc::new(MemoryStore::default());
    let (turul, mut desk) = signed_in();
    turul.world().answer("GET /v1/reviews", Answer::hang_up());
    desk.press(Key::F5);
    // What is known stays, and is not called current.
    let texts = desk.sees("Not up to date.");
    assert!(texts.contains("6f1c0d52"), "{texts}");
    turul.world().instead.clear();
    desk.loses("Not up to date.");

    let port = {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.local_addr().unwrap().port()
    };
    let address = format!("http://127.0.0.1:{port}");
    store_session(&store, &address);
    let mut desk = Desk::open(settings(&address, "", store));
    desk.sees("Try again");
    desk.press(Key::Enter);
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

// --- accounts --------------------------------------------------------------------------

#[test]
fn accounts_are_linked_with_one_sign_in_and_typed_credentials() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num3);
    desk.sees("work-items");
    desk.click("Link all missing");
    desk.sees("Turul will use this bearer credential");
    desk.types("personal-credential");
    assert!(!desk.texts().contains("personal-credential"));
    desk.press(Key::Enter);
    desk.sees("Turul will use this aws credential");
    // The first field of a key pair is a name and may be seen, the others may not.
    desk.types("AKIAIOSFODNN7EXAMPLE");
    desk.press(Key::Enter);
    desk.types("cloud-hidden");
    let texts = desk.texts();
    assert!(texts.contains("AKIAIOSFODNN7EXAMPLE"), "{texts}");
    assert!(!texts.contains("cloud-hidden"), "{texts}");
    desk.press(Key::Enter);
    desk.press(Key::Enter);
    desk.sees("need a secret access key and a session token");
    desk.fill("Session token", "cloud-session");
    assert!(!desk.texts().contains("cloud-session"));
    desk.press(Key::Enter);
    desk.loses("Turul will use this");
    desk.loses("not linked");
    assert_eq!(turul.stub.asked("/provider/device").len(), 1);
}

#[test]
fn accounts_are_checked_and_unlinked() {
    let (turul, mut desk) = signed_in();
    desk.click("Accounts");
    desk.click("Link personal");
    desk.sees("It goes to the server");
    let refusal = Answer::error(403, "provider_denied", "the provider refused this token");
    turul.world().answer("PUT /v1/accounts/personal", refusal);
    desk.types("bad");
    desk.press(Key::Enter);
    desk.sees("refused this token");
    turul.world().instead.clear();
    assert_eq!(desk.focused(), "Token");
    desk.fill("Token", "good");
    desk.click("Link");
    desk.click("Check personal");
    desk.sees("personal works.");
    desk.click("Unlink personal");
    desk.sees("Are you sure?");
    desk.click("Yes");
    desk.click("Link personal");
    desk.press(Key::Escape);
    desk.loses("It goes to the server");
}

// --- asking for reviews ----------------------------------------------------------------

#[test]
fn a_change_is_reviewed_and_watched_without_a_mouse() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::N);
    desk.sees("Related changes");
    assert_eq!(desk.focused(), "Change");
    desk.types("wrong..");
    desk.press(Key::Enter);
    desk.sees("both sides of the dots");
    assert_eq!(desk.focused(), "Change");
    for _ in 0..7 {
        desk.press(Key::Backspace);
    }
    desk.types("102");
    desk.press(Key::Tab);
    assert_eq!(desk.focused(), "Tickets");
    desk.types("SHOP-7");
    desk.press(Key::Enter);
    let texts = desk.sees("2 findings, 4 gaps");
    assert!(texts.contains("Change 102"), "{texts}");
    let sent = posts(&turul)[0].json();
    assert_eq!(sent["profile"], "backend");
    assert_eq!(sent["selection"]["change"], 102);
    assert_eq!(sent["tickets"][0], "SHOP-7");
}

#[test]
fn a_running_review_is_stopped_after_a_question() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Endless;
    desk.click("New review");
    desk.fill("Change", "101");
    desk.click("Ask for the review");
    desk.sees("1 review running");
    desk.press(Key::Num3);
    desk.sees("The review has not finished yet.");
    desk.press(Key::X);
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    desk.sees("cancelled");
}

#[test]
fn local_files_are_listed_before_they_are_sent() {
    let repository = Repository::new(&[("src/a.cs", "one\n"), ("gone.cs", "text\n")]);
    repository.write("src/a.cs", "two\n");
    repository.write("src/new.cs", "new\n");
    repository.write("image.png", "\0binary");
    std::fs::remove_file(repository.path().join("gone.cs")).unwrap();
    let (turul, mut desk) = signed_in();
    desk.click("New review");
    desk.click("send my uncommitted work");
    desk.fill("Local repository", &repository.path().display().to_string());
    desk.press(Key::Tab);
    let texts = desk.sees("3 local files");
    for line in [
        "added    src/new.cs",
        "deleted  gone.cs",
        "modified src/a.cs",
        "image.png",
        "Not sent, so the review will not see them:",
    ] {
        assert!(texts.contains(line), "{line}: {texts}");
    }
    repository.write("src/late.cs", "late\n");
    desk.click("Ask for the review");
    desk.sees("The local files have changed");
    desk.sees("src/late.cs");
    assert!(posts(&turul).is_empty());
    desk.click("Ask for the review");
    desk.sees("2 findings, 4 gaps");
    let sent = posts(&turul)[0].json();
    assert_eq!(sent["pending"].as_array().unwrap().len(), 4);
}

// --- one review ------------------------------------------------------------------------

#[test]
fn every_part_of_a_review_can_be_reached() {
    let (_turul, mut desk) = reviewed();
    desk.sees("concurrency review by reviewer failed");
    for (key, name, text) in [
        (
            Key::Num2,
            "2 Findings",
            "A possible race that nobody settled",
        ),
        (
            Key::Num3,
            "3 Context",
            "builds: the build server did not answer",
        ),
        (
            Key::Num4,
            "4 Diff",
            "src/OrdersController.cs (modified, 1 finding)",
        ),
        (Key::Num5, "5 Graph", "3 nodes"),
        (Key::Num6, "6 Evidence", "names_paths_and_source_withheld"),
        (Key::Num7, "7 Usage", "these numbers are too low"),
        (
            Key::Num1,
            "1 Overview",
            "Limits: what this review could not know",
        ),
    ] {
        desk.press(key);
        desk.sees(text);
        desk.click("1 Overview");
        desk.click(name);
        desk.sees(text);
    }
    desk.press(Key::Escape);
    desk.sees("7a2d1e63");
    // The way back leads to the same row.
    assert!(desk.focused().starts_with("6f1c0d52"));
}

#[test]
fn signals_are_not_findings_and_refuted_claims_are_folded() {
    let (_turul, mut desk) = reviewed();
    desk.press(Key::Num2);
    let texts = desk.sees("They are not findings.");
    let place = |text: &str| {
        let place = texts.find(text);
        place.unwrap_or_else(|| panic!("{text}: {texts}"))
    };
    assert!(place("removed endpoint") < place("Signals"));
    assert!(place("Signals") < place("A possible race that nobody settled"));
    assert!(texts.contains("so there may be more"), "{texts}");
    assert!(texts.contains("1 refuted claim"), "{texts}");
    desk.click("1 refuted claim");
    desk.sees("refuted");
}

#[test]
fn a_finding_leads_to_its_code() {
    let (turul, mut desk) = reviewed();
    desk.press(Key::Num2);
    desk.sees("src/OrdersController.cs:");
    assert!(desk.focused().contains("src/OrdersController.cs"));
    desk.press(Key::Enter);
    let texts = desk.sees("* finding: The storefront calls a removed endpoint");
    assert!(texts.contains("a finding points here"), "{texts}");
    let asked = turul.stub.asked(&format!("/v1/reviews/{FINISHED}/diff"));
    let last = asked.last().unwrap();
    let path = last.field("path");
    assert_eq!(path.as_deref(), Some("src/OrdersController.cs"));
    assert_eq!(last.field("source").as_deref(), Some("orders"));
    assert_eq!(asked.len(), 1);

    desk.press(Key::N);
    desk.sees("src/Startup.cs");
    desk.loses("src/OrdersController.cs");
    desk.click("Previous file");
    desk.sees("src/OrdersController.cs");
    desk.press(Key::S);
    desk.sees("storefront");
    desk.press(Key::F);
}

#[test]
fn the_graph_can_be_walked_with_the_keyboard() {
    let (turul, mut desk) = reviewed();
    desk.press(Key::Num5);
    desk.sees("3 nodes");
    desk.sees("Centre on this");
    // The arrow keys reach every node and do not leave the graph.
    let mut seen = std::collections::HashSet::new();
    let (up, down) = (Key::ArrowUp, Key::ArrowDown);
    let (left, right) = (Key::ArrowLeft, Key::ArrowRight);
    for key in [down, down, up, up, left, left, up, right, right] {
        desk.press(key);
        seen.insert(desk.focused());
    }
    assert!(seen.iter().all(|name| name.contains(" in ")), "{seen:?}");
    assert_eq!(seen.len(), 3, "{seen:?}");
    desk.press(Key::Enter);
    desk.sees("within 2 steps of one node");
    let last = || {
        let asked = turul.stub.asked(&format!("/v1/reviews/{FINISHED}/graph"));
        let last = asked.last().unwrap();
        (last.field("focus"), last.field("depth"))
    };
    assert!(last().0.is_some());
    desk.press(Key::Plus);
    desk.sees("within 3 steps of one node");
    assert_eq!(last().1.as_deref(), Some("3"));
    desk.press(Key::Minus);
    desk.sees("within 2 steps");
    desk.click("Show all");
    desk.loses("within");
    desk.sees("3 nodes");
    assert_eq!(last().0, None);
}

#[test]
fn failed_and_withheld_reviews_say_so() {
    let (_turul, mut desk) = signed_in();
    desk.press(Key::ArrowDown);
    desk.press(Key::Enter);
    desk.sees("denied access");
    desk.press(Key::Num2);
    let texts = desk.texts();
    assert!(
        !texts.contains("no findings") && !texts.contains("0 findings"),
        "{texts}"
    );
    desk.press(Key::Escape);
    let texts = desk.sees("(title withheld)");
    assert!(!texts.contains("0 findings"), "{texts}");
}

#[test]
fn a_review_that_may_not_be_seen_any_more_disappears() {
    let (turul, mut desk) = reviewed();
    desk.press(Key::Num4);
    desk.sees("a finding points here");
    let refusal = Answer::error(403, "account_not_linked", "link the account code first");
    let call = format!("GET /v1/reviews/{FINISHED}");
    turul.world().answer(&call, refusal);
    desk.press(Key::F5);
    let texts = desk.sees("ink the account code first");
    assert!(!texts.contains("a finding points here"), "{texts}");
}

// --- the window ------------------------------------------------------------------------

#[test]
fn a_window_that_waits_does_not_paint() {
    let (_turul, mut desk) = reviewed();
    let rests = |desk: &mut Desk| {
        desk.until("at rest", |_| true);
        for _ in 0..200 {
            desk.harness.step();
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
        let views = &desk.harness.output().viewport_output;
        let delay = views.values().map(|view| view.repaint_delay).min();
        assert!(
            delay.unwrap() >= std::time::Duration::from_millis(100),
            "{delay:?}"
        );
    };
    rests(&mut desk);
    desk.press(Key::Num4);
    rests(&mut desk);
    desk.press(Key::Num5);
    rests(&mut desk);
    desk.click("Sign out");
    rests(&mut desk);
}

#[test]
fn a_small_window_shows_everything() {
    let (_turul, mut desk) = reviewed();
    desk.resize(420.0, 320.0);
    for key in [
        Key::Num1,
        Key::Num2,
        Key::Num3,
        Key::Num4,
        Key::Num5,
        Key::Num6,
        Key::Num7,
    ] {
        desk.press(key);
        desk.press(Key::PageDown);
        desk.press(Key::End);
        desk.texts();
    }
    desk.press(Key::Escape);
    desk.sees("6f1c0d52");
    desk.command(Key::Num2);
    desk.sees("Ask for the review");
    desk.command(Key::Num3);
    desk.sees("work-items");
}
