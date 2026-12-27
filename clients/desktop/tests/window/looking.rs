//! Looking things up beside a conversation.

use eframe::egui::Key;
use serde_json::json;
use turul_testkit::Answer;

use crate::{ASKED, STAFF, answered, lookups, posts, signed_in};

const SOURCES: &str = "What this profile can look things up in";

#[test]
fn sources_are_opened_one_from_another() {
    let (turul, mut desk) = answered();
    desk.tab_to("source e2: ");
    let from = desk.focused();
    desk.press(Key::Enter);
    let texts = desk.sees("Only staff may cancel.\n");
    assert!(texts.contains("e2: file docs/cancel.md"), "{texts}");
    // The conversation stays beside it.
    assert!(texts.contains(STAFF), "{texts}");
    // There is more of it, and the lines have their numbers.
    let more = json!({"gaps": [], "cut": false, "items": [{"kind": "file", "source": "orders",
        "title": "docs/cancel.md", "place": "docs/cancel.md:10-11", "text": "ten\neleven",
        "first": 10, "last": 11, "total": 11, "cut": false,
        "open": {"tool": "open", "reference": "docs/cancel.md"}}]});
    turul
        .world()
        .answer("POST /v1/lookups", Answer::json(200, &more));
    desk.click("Lines after these");
    desk.sees("ten\neleven\n");
    desk.sees("file docs/cancel.md:10-11 in orders");
    assert_eq!(lookups(&turul)[0]["first"], 10);
    turul.world().instead.clear();
    desk.click("Back");
    desk.click("Whole file");
    desk.until("the whole file", |_| lookups(&turul).len() == 2);
    assert_eq!(lookups(&turul)[1]["reference"], "docs/cancel.md");
    assert!(lookups(&turul)[1]["first"].is_null());
    desk.press(Key::Escape);
    desk.sees("Whole file");
    desk.press(Key::Escape);
    desk.loses("Close the panel\n");
    // The way back leads to the source that was opened.
    assert_eq!(desk.focused(), from);
    desk.press(Key::Escape);
    assert_eq!(desk.focused(), "Question");
}

#[test]
fn a_source_that_was_clicked_shows_what_it_says() {
    let (_turul, mut desk) = answered();
    desk.click_about("e1 work-item SHOP-12 in tickets");
    let texts = desk.sees("Ilona Varga writes.");
    // An address is something to read and never opens anything.
    assert!(texts.contains("https://tickets.example/SHOP-12"), "{texts}");
    desk.click_about("Copy work-item SHOP-12");
    assert!(
        desk.copied.contains("Ilona Varga writes."),
        "{}",
        desk.copied
    );
    desk.click("Close the panel");
    desk.loses("Ilona Varga writes.");
    desk.sees(STAFF);
}

#[test]
fn a_window_without_room_shows_one_thing_at_a_time() {
    let (_turul, mut desk) = answered();
    desk.resize(900.0, 820.0);
    desk.click_about("e1 work-item SHOP-12 in tickets");
    let texts = desk.sees("Ilona Varga writes.");
    assert!(!texts.contains(STAFF), "{texts}");
    desk.click("Back");
    let texts = desk.sees(STAFF);
    assert!(!texts.contains("Ilona Varga writes."), "{texts}");
}

#[test]
fn things_are_looked_up_with_fields() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num2);
    desk.sees(SOURCES);
    desk.sees("The order service");
    let first = desk.focused();
    assert_eq!(first, "Words");
    desk.press(Key::Enter);
    desk.sees("rite ");
    assert!(lookups(&turul).is_empty());
    desk.types("cancel");
    desk.press(Key::Enter);
    desk.sees("search cancel");
    desk.sees("work-item SHOP-12 in tickets");
    assert_eq!(lookups(&turul)[0]["about"], "cancel");
    assert_eq!(desk.focused(), "Back");
    // What was found opens another page.
    desk.tab_to("work-item SHOP-12");
    desk.press(Key::Enter);
    desk.until("the ticket", |_| lookups(&turul).len() == 2);
    desk.loses("docs/cancel.md");
    desk.press(Key::Escape);
    desk.sees("docs/cancel.md");
    assert!(desk.focused().contains("SHOP-12"));
    desk.press(Key::Escape);
    desk.sees(SOURCES);
    assert_eq!(desk.focused(), first);

    desk.click("Rows");
    desk.fill("Table", "requests");
    desk.fill("Conditions", "Status is 500");
    desk.click("Look it up");
    desk.sees("Write a condition such as");
    assert_eq!(lookups(&turul).len(), 2);
    desk.fill("Conditions", "Status=500");
    desk.click("Look it up");
    let texts = desk.sees("Ilona Varga");
    assert!(texts.contains("Caller"), "{texts}");
    let sent = lookups(&turul);
    let sent = sent.last().unwrap();
    assert_eq!(sent["table"], "requests");
    assert_eq!(sent["filters"][0]["value"], "500");
    assert!(posts(&turul).is_empty());
}

#[test]
fn a_source_or_a_table_fills_in_where_to_look() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num2);
    desk.click("Search in tickets");
    desk.fill("Words", "cancel");
    desk.press(Key::Enter);
    desk.sees("work-item SHOP-12 in tickets");
    assert_eq!(lookups(&turul)[0]["sources"], json!(["tickets"]));
    desk.press(Key::Escape);
    desk.click("requests");
    desk.click("Look it up");
    desk.sees("Ilona Varga");
    let sent = &lookups(&turul)[1];
    assert_eq!(sent["tool"], "rows");
    assert_eq!(sent["table"], "requests");
    assert_eq!(sent["sources"], json!(["logs"]));
}

#[test]
fn a_page_says_why_there_is_nothing() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num2);
    desk.click("Close the panel");
    desk.loses(SOURCES);
    desk.click("Open");
    desk.fill("What", "SHOP-99");
    desk.press(Key::Enter);
    desk.sees("there is no such thing here");
    desk.press(Key::Escape);
    let away = Answer::error(502, "unavailable", "the tickets do not answer");
    turul.world().answer("POST /v1/lookups", away);
    desk.click("Look it up");
    desk.sees("The tickets do not answer.");
    turul.world().instead.clear();
    desk.click("Read this again");
    desk.sees("there is no such thing here");
    assert!(posts(&turul).is_empty());
}

#[test]
fn sources_that_cannot_be_read_are_read_again() {
    let (turul, mut desk) = signed_in();
    let call = "GET /v1/profiles/backend/sources";
    let away = Answer::error(503, "unavailable", "the workspace is not ready");
    turul.world().answer(call, away);
    desk.command(Key::Num2);
    desk.sees("he workspace is not ready");
    turul.world().instead.clear();
    desk.click("Read this again");
    desk.sees("The order service");
    desk.loses("he workspace is not ready");
}

#[test]
fn what_is_beside_a_conversation_goes_with_it() {
    let (_turul, mut desk) = answered();
    desk.click_about("e1 work-item SHOP-12 in tickets");
    desk.sees("Ilona Varga writes.");
    desk.click_row("Hostile");
    desk.sees("the model declined to answer");
    desk.loses("Ilona Varga writes.");
    // The other places have no room for it.
    desk.command(Key::Num2);
    desk.sees(SOURCES);
    desk.command(Key::Num3);
    desk.loses(SOURCES);
    desk.command(Key::Num1);
    desk.click_row(ASKED);
    desk.sees(STAFF);
}
