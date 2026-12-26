//! What is around everything else: the list, the palette, the keys and the looks.

use std::sync::Arc;
use std::time::Duration;

use eframe::egui::{Key, Modifiers};
use serde_json::Value;
use turul_desktop::Settings;
use turul_sdk::MemoryStore;
use turul_testkit::questions::{UNANSWERED, long};
use turul_testkit::turul::Outcome;
use turul_testkit::{Scratch, Turul};

use crate::desk::Desk;
use crate::{ASKED, STAFF, THEN, answered, open, posts, sign_in, signed_in};

fn rests(desk: &mut Desk) {
    for _ in 0..200 {
        desk.step();
        std::thread::sleep(Duration::from_millis(5));
    }
    let views = &desk.harness.output().viewport_output;
    let delay = views.values().map(|view| view.repaint_delay).min();
    assert!(delay.unwrap() >= Duration::from_millis(100), "{delay:?}");
}

#[test]
fn a_window_that_waits_does_not_paint() {
    let (_turul, mut desk) = answered();
    rests(&mut desk);
    desk.click_about("e1 work-item SHOP-12 in tickets");
    desk.sees("Ilona Varga writes.");
    rests(&mut desk);
    desk.command(Key::Num2);
    desk.sees("The order service");
    rests(&mut desk);
    desk.command(Key::N);
    rests(&mut desk);
    desk.command(Key::K);
    desk.sees("Commands");
    rests(&mut desk);
    desk.types("sign out");
    desk.press(Key::Enter);
    desk.sees("Are you sure?");
    rests(&mut desk);
}

#[test]
fn a_small_window_shows_everything() {
    let (turul, mut desk) = answered();
    desk.resize(420.0, 320.0);
    for _ in 0..12 {
        desk.press(Key::PageUp);
    }
    desk.texts();
    desk.click(&format!("Details {ASKED}"));
    for part in ["Sent", "Usage", "Shown"] {
        desk.click(part);
        desk.press(Key::PageDown);
        desk.press(Key::End);
        desk.texts();
    }
    desk.press(Key::Escape);
    desk.types("And since when?");
    desk.press(Key::Enter);
    desk.sees("Details And since when?");
    assert_eq!(posts(&turul).len(), 1);
    desk.command(Key::Num2);
    desk.sees("Look it up");
    desk.command(Key::Num3);
    desk.sees("work-items");
    desk.command(Key::Comma);
    desk.sees("Keep what was looked up unfolded");
    desk.command(Key::K);
    desk.sees("Commands");
    desk.press(Key::Escape);
    desk.command(Key::N);
    desk.sees("What do you want to know?");
}

// --- the list --------------------------------------------------------------------------

#[test]
fn a_narrow_window_keeps_the_conversations_in_a_drawer() {
    let (_turul, mut desk) = signed_in();
    desk.resize(600.0, 700.0);
    desk.loses(ASKED);
    desk.click("Show the conversations");
    desk.sees(ASKED);
    desk.press(Key::Escape);
    desk.loses(ASKED);
    assert_eq!(desk.focused(), "Question");
    desk.command(Key::B);
    desk.click_row(ASKED);
    let texts = desk.sees(STAFF);
    // It is out of the way as soon as something has been chosen.
    assert!(!texts.contains("Hide the conversations"), "{texts}");
}

#[test]
fn neighbours_in_the_list_are_reached_with_keys() {
    let (_turul, mut desk) = signed_in();
    desk.command(Key::PageDown);
    desk.sees(STAFF);
    desk.command(Key::PageDown);
    desk.sees("the model declined to answer");
    desk.command(Key::PageUp);
    desk.sees(STAFF);
    // There is nothing before the first one.
    desk.command(Key::PageUp);
    desk.sees(STAFF);
}

#[test]
fn older_conversations_come_when_they_are_wanted() {
    let turul = Turul::start();
    let mut questions = long(60);
    for question in &mut questions {
        question["conversation"] = question["id"].clone();
        question["request"]["follows"] = Value::Null;
    }
    turul.world().questions = questions;
    let mut desk = open(&turul);
    desk.click("Sign in");
    let texts = desk.sees("Why 60?");
    assert!(!texts.contains("Why 5?"), "{texts}");
    desk.click("Older conversations");
    desk.sees("Why 5?");
    desk.loses("Older conversations");
}

#[test]
fn an_empty_history_says_what_will_be_there() {
    let turul = Turul::start();
    turul.world().questions.clear();
    let mut desk = open(&turul);
    desk.click("Sign in");
    desk.sees("Your questions will be here.");
    desk.types("Who may stop an order?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    desk.loses("Your questions will be here.");
}

// --- the palette -----------------------------------------------------------------------

#[test]
fn the_palette_finds_conversations_and_commands() {
    let (_turul, mut desk) = signed_in();
    desk.command(Key::K);
    desk.sees("Commands");
    assert_eq!(desk.focused(), "Search");
    // A later question of a conversation finds it, too.
    desk.types("decided");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    desk.loses("Commands");
    assert_eq!(desk.focused(), "Question");

    desk.command(Key::K);
    desk.types("nothing like that");
    desk.sees("Nothing here is called that.");
    desk.press(Key::Enter);
    desk.sees("Nothing here is called that.");
    desk.press(Key::Escape);
    desk.loses("Nothing here is called that.");
    assert_eq!(desk.focused(), "Question");

    desk.command(Key::K);
    desk.types("rows");
    desk.press(Key::Enter);
    desk.sees("Conditions");
    desk.command(Key::K);
    desk.press(Key::ArrowDown);
    desk.press(Key::ArrowDown);
    desk.press(Key::Enter);
    desk.sees("work-items");
    // The same key closes it again.
    desk.command(Key::K);
    desk.sees("Commands");
    desk.command(Key::K);
    desk.loses("Commands");
}

#[test]
fn the_shortcuts_are_a_key_away() {
    let (_turul, mut desk) = signed_in();
    desk.command(Key::Slash);
    desk.sees("Search conversations and commands");
    assert_eq!(desk.focused(), "Close");
    desk.press(Key::Escape);
    desk.loses("Search conversations and commands");
    assert_eq!(desk.focused(), "Question");
}

// --- the looks -------------------------------------------------------------------------

#[test]
fn the_window_looks_the_same_the_next_time() {
    let turul = Turul::start();
    let scratch = Scratch::new("looks");
    let store = Arc::new(MemoryStore::default());
    let start = || {
        let store = store.clone();
        Desk::open(Settings {
            memory: Some(scratch.path().join("desktop.json")),
            open_store: Box::new(move || Ok(store.clone())),
            ..crate::desk::settings(turul.url(), "", Arc::new(MemoryStore::default()))
        })
    };
    let mut desk = start();
    sign_in(&mut desk);
    let is_dark = |desk: &Desk| desk.harness.ctx.global_style().visuals.dark_mode;
    desk.command(Key::Comma);
    for (name, dark) in [("Dark", true), ("Light", false), ("Dark", true)] {
        desk.click(name);
        assert_eq!(is_dark(&desk), dark, "{name}");
    }
    desk.click("Keep what was looked up unfolded");
    desk.click("Larger");
    desk.sees("110 %");
    desk.command(Key::B);
    desk.loses(ASKED);
    drop(desk);

    let kept = std::fs::read_to_string(scratch.path().join("window.json")).unwrap();
    let kept: Value = serde_json::from_str(&kept).unwrap();
    assert_eq!(kept["theme"], "dark");
    assert_eq!(kept["sidebar"], false);

    let mut desk = start();
    let texts = desk.sees("What do you want to know?");
    assert!(is_dark(&desk));
    assert!(!texts.contains("Hide the conversations"), "{texts}");
    desk.command(Key::Comma);
    desk.sees("110 %");
    // The harness only clicks right at the usual size.
    desk.tab_to("Smaller");
    desk.press(Key::Enter);
    desk.sees("100 %");
    desk.command(Key::B);
    desk.click_row(ASKED);
    // What was looked up stays unfolded.
    desk.sees("Searched for order cancel");
}

#[test]
fn the_title_says_what_is_open() {
    let (_turul, mut desk) = answered();
    assert_eq!(desk.title, format!("{ASKED} \u{2013} Turul"));
    desk.command(Key::N);
    desk.texts();
    assert!(!desk.title.contains(ASKED), "{}", desk.title);
}

#[test]
fn an_answer_calls_for_somebody_who_looks_elsewhere() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Endless;
    desk.types("Who may stop an order?");
    desk.press(Key::Enter);
    desk.sees("1 question running");
    desk.has_focus(false);
    desk.texts();
    assert!(!desk.calls);
    turul.world().outcome = Outcome::Answered;
    desk.sees(STAFF);
    desk.until("the attention", |_| true);
    assert!(desk.calls);
}

#[test]
fn good_news_goes_by_itself_and_problems_stay() {
    let (turul, mut desk) = answered();
    desk.click(&format!("Copy {ASKED}"));
    desk.sees("The question has been copied.");
    desk.loses("The question has been copied.");
    let away = turul_testkit::Answer::error(409, "conflict", "the question has already finished");
    turul.world().outcome = Outcome::Endless;
    desk.types("Is anybody there?");
    desk.press(Key::Enter);
    desk.sees("Searched for order cancel");
    let id = turul.world().questions[0]["id"]
        .as_str()
        .unwrap()
        .to_owned();
    turul
        .world()
        .answer(&format!("POST /v1/questions/{id}/cancel"), away);
    desk.click("Stop");
    desk.sees("he question has already finished");
    for _ in 0..60 {
        desk.step();
    }
    desk.sees("he question has already finished");
    desk.press(Key::Escape);
    desk.loses("he question has already finished");
}

// --- long conversations ----------------------------------------------------------------

#[test]
fn a_long_conversation_starts_at_its_end() {
    let turul = Turul::start();
    turul.world().questions = long(30);
    let mut desk = open(&turul);
    desk.click("Sign in");
    desk.click_row("Why 1?");
    desk.sees("Details Why 30?");
    let settled = |desk: &mut Desk| {
        desk.until("everything", |texts| !texts.contains("Loading"));
        for _ in 0..5 {
            desk.step();
        }
    };
    settled(&mut desk);
    let at = desk
        .top_of("Change Why 30?")
        .expect("the last question is in view");
    let texts = desk.texts();
    assert!(!texts.contains("Details Why 5?"), "{texts}");
    // Only what is drawn has been fetched.
    let first = "/v1/questions/00000005-0000-4000-8000-000000000000";
    assert!(turul.stub.asked(first).is_empty());

    desk.press_with(Modifiers::ALT, Key::ArrowUp);
    settled(&mut desk);
    let before = desk
        .top_of("Change Why 29?")
        .expect("the question before it");
    assert!((before - at).abs() < 40.0, "{before} {at}");
    desk.press_with(Modifiers::ALT, Key::ArrowDown);
    settled(&mut desk);
    assert!(desk.top_of("Change Why 30?").is_some());

    desk.click("Show earlier questions");
    desk.sees("Details Why 7?");
    settled(&mut desk);
    assert!(desk.top_of("Change Why 30?").is_none());
    desk.click("Go to the end");
    settled(&mut desk);
    assert!(desk.top_of("Details Why 30?").is_some());
}

#[test]
fn a_new_question_starts_at_the_top_of_the_view() {
    let (_turul, mut desk) = answered();
    desk.types("Since when?");
    desk.press(Key::Enter);
    desk.sees("Details Since when?");
    for _ in 0..5 {
        desk.step();
    }
    let top = desk.top_of("Change Since when?").expect("in view");
    assert!(top < 200.0, "{top}");
    assert!(desk.top_of(&format!("Change {THEN}")).is_none());
}

#[test]
fn a_question_that_is_gone_leaves_the_window_usable() {
    let (turul, mut desk) = signed_in();
    turul
        .world()
        .questions
        .retain(|question| question["id"] != UNANSWERED);
    desk.click_row("Hostile");
    desk.sees("here is no such question");
    desk.loses("Hostile");
    desk.command(Key::N);
    desk.types("Who may stop an order?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    assert!(posts(&turul)[0]["follows"].is_null());
}
