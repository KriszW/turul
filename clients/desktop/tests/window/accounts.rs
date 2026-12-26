//! Linking accounts, checking them and taking them away.

use eframe::egui::Key;
use turul_testkit::Answer;
use turul_testkit::browser::{browse, start};
use turul_testkit::turul::by_page;

use crate::{desk, sign_in, signed_in};

#[test]
fn all_accounts_are_linked_one_after_the_other() {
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
    // One agreement was enough for both accounts of the same provider.
    assert_eq!(turul.stub.asked("/provider/device").len(), 1);

    desk.click("Check all linked");
    for name in ["code", "work-items", "personal", "cloud"] {
        desk.sees(&format!("{name} works."));
    }
}

#[test]
fn an_account_without_codes_is_linked_on_a_page_of_this_computer() {
    let (turul, mut desk) = desk();
    turul.world().accounts.push(by_page());
    sign_in(&mut desk);
    desk.click_about("Accounts");
    desk.click("Link mail");
    let texts = desk.sees("Open this page on this computer:");
    assert!(texts.contains("The page lasts 10 minutes."), "{texts}");
    for text in ["enter this code", "Copy the code"] {
        assert!(!texts.contains(text), "{texts}");
    }
    assert_eq!(desk.focused(), "Open the page here");
    browse(start(&texts).expect("an address"));
    desk.sees("Check mail");
}

#[test]
fn accounts_are_checked_and_unlinked() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num3);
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
    // Nothing is said any more about an account that is gone.
    let texts = desk.texts();
    assert!(!texts.contains("personal works."), "{texts}");
    desk.press(Key::Escape);
    desk.loses("It goes to the server");
    desk.press(Key::Escape);
    desk.sees("What do you want to know?");
    assert_eq!(desk.focused(), "Question");
}

#[test]
fn a_check_that_fails_says_why() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num3);
    desk.click("Link personal");
    desk.types("good");
    desk.press(Key::Enter);
    desk.sees("Check personal");
    let refusal = Answer::error(403, "provider_denied", "the provider refused this token");
    turul
        .world()
        .answer("POST /v1/accounts/personal/check", refusal);
    desk.click("Check personal");
    let texts = desk.sees("he provider refused this token");
    assert!(!texts.contains("personal works."), "{texts}");
}
