//! The state behind the interfaces, against a pretend server.

use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

use serde_json::json;
use turul_sdk::app::{App, Gate, Question, Section};
use turul_sdk::models::{CredentialKind, ReviewState};
use turul_sdk::{Client, MemoryStore, Secret, Server, Text, TokenStore};
use turul_testkit::turul::{Consent, FAILED, FINISHED, Outcome, WITHHELD};
use turul_testkit::{Answer, Repository, Turul};

struct Desk {
    turul: Turul,
    client: Client,
    app: App,
}

fn client(turul: &Turul, store: Arc<dyn TokenStore>) -> Client {
    Client::new(Server::new(turul.url(), None).unwrap(), store)
}

fn desk() -> Desk {
    let turul = Turul::start();
    let client = client(&turul, Arc::new(MemoryStore::default()));
    let app = App::new(client.clone(), || ());
    Desk { turul, client, app }
}

fn signed_in() -> Desk {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    desk.app.sign_in();
    desk.until("everything is there", |app| {
        app.profiles.value.is_some() && app.accounts.value.is_some() && app.history.value.is_some()
    });
    desk
}

impl Desk {
    #[track_caller]
    fn until(&mut self, what: &str, holds: impl Fn(&App) -> bool) {
        let start = Instant::now();
        while !holds(&self.app) {
            assert!(start.elapsed() < Duration::from_secs(20), "never: {what}");
            self.app.update();
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn review_state(&self) -> Option<ReviewState> {
        Some(self.app.open.as_ref()?.review.value.as_ref()?.state)
    }
}

fn names(names: &[&str]) -> Vec<Text> {
    names.iter().map(|name| Text::from(*name)).collect()
}

fn finished(app: &App) -> bool {
    let open = app
        .open
        .as_ref()
        .and_then(|open| open.review.value.as_ref());
    open.is_some_and(|review| review.state.is_final())
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_the_code_and_then_everything() {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    desk.turul.world().consent = Consent::Wait;
    desk.app.sign_in();
    desk.until("the code", |app| {
        app.agreement.as_ref().is_some_and(|a| a.prompt.is_some())
    });
    desk.turul.world().consent = Consent::Agree;
    desk.until("the history", |app| app.history.value.is_some());
    assert!(desk.app.agreement.is_none());
    assert!(matches!(&desk.app.gate, Gate::Open(me) if me.subject == "alice"));
    desk.until("the profiles", |app| !app.form.profile.is_empty());
}

#[test]
fn a_sign_in_can_be_refused_or_stopped() {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    desk.turul.world().consent = Consent::Refuse;
    desk.app.sign_in();
    desk.until("a problem", |app| {
        app.notice.as_ref().is_some_and(|n| n.is_problem)
    });
    assert!(matches!(desk.app.gate, Gate::SignedOut));

    desk.turul.world().consent = Consent::Wait;
    desk.app.sign_in();
    desk.until("the code", |app| {
        app.agreement.as_ref().is_some_and(|a| a.prompt.is_some())
    });
    desk.app.stop_signing_in();
    assert!(desk.app.agreement.is_none());
    // The stopped one must not disturb the next one.
    desk.turul.world().consent = Consent::Agree;
    desk.app.sign_in();
    desk.until("signed in", |app| matches!(app.gate, Gate::Open(_)));
    assert!(desk.app.notice.is_none());
}

#[test]
fn a_typed_token_signs_in_where_there_is_no_page() {
    let mut desk = desk();
    desk.turul.world().by_token = true;
    desk.turul.world().allow("handed-out");
    desk.until("the way to sign in", |app| app.takes_token);
    desk.app.sign_in_with_token(Secret::new("wrong"));
    desk.until("a problem", |app| app.notice.is_some());
    assert!(matches!(desk.app.gate, Gate::SignedOut));
    desk.app.sign_in_with_token(Secret::new("handed-out"));
    desk.until("signed in", |app| matches!(app.gate, Gate::Open(_)));
}

#[test]
fn a_server_that_is_away_can_be_tried_again() {
    let mut desk = desk();
    desk.turul.world().answer(
        "GET /v1/auth",
        Answer::error(503, "unavailable", "starting"),
    );
    desk.app.check_sign_in();
    desk.until("the failure", |app| matches!(app.gate, Gate::Failed(_)));
    desk.turul.world().instead.clear();
    desk.app.check_sign_in();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
}

#[test]
fn signing_out_elsewhere_forgets_everything() {
    let mut desk = signed_in();
    desk.app.show(FINISHED.parse().unwrap());
    desk.until("the review", finished);
    desk.client.sign_out().unwrap();
    desk.app.need(Section::Diff);
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    let app = &desk.app;
    assert!(app.open.is_none() && app.history.value.is_none() && app.accounts.value.is_none());
    assert!(app.notice.is_some());
}

#[test]
fn signing_out_is_asked_about_first() {
    let mut desk = signed_in();
    desk.app.ask(Question::SignOut);
    assert!(desk.client.has_sign_in().unwrap());
    desk.app.confirm();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    assert!(!desk.client.has_sign_in().unwrap());
    assert!(!desk.app.notice.as_ref().unwrap().is_problem);
}

// --- accounts --------------------------------------------------------------------------

#[test]
fn linking_everything_needs_one_sign_in_and_then_asks_for_the_rest() {
    let mut desk = signed_in();
    desk.app.submit();
    assert!(desk.app.form.error.is_some());
    desk.app.link(&[]);
    assert!(desk.app.form.error.is_none(), "it may be out of date");
    assert!(
        desk.app
            .agreement
            .as_ref()
            .unwrap()
            .purpose
            .contains("code, work-items")
    );
    desk.until("the first question", |app| app.typing.is_some());
    assert_eq!(desk.turul.stub.asked("/provider/device").len(), 1);

    let typing = desk.app.typing.as_mut().unwrap();
    assert_eq!(
        (&typing.account.name, typing.kind),
        (&"personal".into(), CredentialKind::Bearer)
    );
    desk.app.send_credential();
    assert!(
        desk.app.typing.as_ref().unwrap().error.is_some(),
        "it is empty"
    );
    desk.app.typing.as_mut().unwrap().values[0] = "typed-key".into();
    let refused = Answer::error(403, "provider_denied", "the key does not work");
    desk.turul
        .world()
        .answer("PUT /v1/accounts/personal", refused);
    desk.app.send_credential();
    desk.until("the refusal", |app| {
        app.typing
            .as_ref()
            .is_some_and(|typing| !typing.sending && typing.error.is_some())
    });
    desk.turul.world().instead.clear();
    desk.app.send_credential();
    desk.until("the next question", |app| {
        app.typing
            .as_ref()
            .is_some_and(|typing| typing.account.name == "cloud")
    });
    desk.app.typing = None;
    desk.until("three accounts", |app| app.linked().len() == 3);
}

#[test]
fn accounts_can_be_linked_before_their_list_is_there() {
    for (asked, purpose) in [(names(&["code"]), "link code"), (vec![], "work-items")] {
        let mut desk = desk();
        desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
        let away = Answer::error(503, "unavailable", "away");
        desk.turul.world().answer("GET /v1/accounts", away);
        desk.app.sign_in();
        desk.until("the failure", |app| app.accounts.error.is_some());
        desk.turul.world().instead.clear();
        desk.app.link(&asked);
        desk.until("the question for these accounts", |app| {
            let agreement = app.agreement.as_ref();
            agreement.is_some_and(|agreement| agreement.purpose.contains(purpose))
        });
        assert!(desk.app.notice.is_none());
        desk.until("the account", |app| app.linked().contains(&"code".into()));
    }
}

#[test]
fn accounts_are_checked_and_unlinked() {
    let mut desk = signed_in();
    desk.app.link(&names(&["code"]));
    desk.until("the account", |app| app.linked() == names(&["code"]));
    desk.app.check_accounts(names(&["code", "cloud"]));
    desk.until("the answers", |app| {
        app.checks.len() == 2 && app.busy.is_empty()
    });
    assert!(desk.app.checks[&"code".into()].is_ok());
    assert!(desk.app.checks[&"cloud".into()].is_err());
    assert!(desk.app.notice.as_ref().unwrap().text.contains("Accounts"));
    desk.app.ask(Question::Unlink("code".into()));
    desk.app.confirm();
    desk.until("nothing is linked", |app| {
        app.accounts.value.is_some() && app.linked().is_empty()
    });
}

// --- asking for a review ---------------------------------------------------------------

#[test]
fn a_review_is_followed_until_it_has_finished() {
    let mut desk = signed_in();
    desk.app.form.change = "102".into();
    desk.app.submit();
    assert!(desk.app.form.sending);
    desk.until("the review", |app| app.open.is_some());
    desk.app.need(Section::Diff);
    assert!(
        desk.app.open.as_ref().unwrap().diff.is_untouched(),
        "there is no result yet"
    );
    desk.until("the end", finished);
    assert_eq!(desk.review_state(), Some(ReviewState::Completed));
    for section in Section::ALL {
        desk.app.need(section);
    }
    desk.until("every part", |app| {
        let open = app.open.as_ref().unwrap();
        open.diff.value.is_some()
            && open.graph.value.is_some()
            && open.context.value.is_some()
            && open.evidence.value.is_some()
            && open.usage.value.is_some()
    });
    desk.until("the history knows", |app| {
        let rows = app.history.value.as_ref().unwrap();
        rows.len() == 4 && rows[0].state == ReviewState::Completed
    });
}

#[test]
fn a_lost_answer_does_not_start_a_second_review() {
    let mut desk = signed_in();
    desk.app.form.change = "102".into();
    desk.turul
        .world()
        .answer("POST /v1/reviews", Answer::hang_up());
    desk.app.submit();
    desk.until("the failure", |app| !app.form.sending);
    assert!(desk.app.form.error.is_some());
    desk.turul.world().instead.clear();
    desk.app.submit();
    desk.until("the review", |app| app.open.is_some());
    let asked = desk.turul.stub.asked("/v1/reviews");
    let keys: Vec<_> = asked
        .iter()
        .filter_map(|r| r.header("idempotency-key"))
        .collect();
    assert!(
        keys.len() >= 2 && keys.iter().all(|key| *key == keys[0]),
        "{keys:?}"
    );
}

#[test]
fn uncommitted_work_is_seen_before_it_is_sent() {
    let mut desk = signed_in();
    let repository = Repository::new(&[("a.py", "1\n")]);
    repository.write("a.py", "2\n");
    desk.app.form.repository = repository.path().to_string_lossy().into_owned();
    desk.app.form.uncommitted = true;
    desk.app.read_work();
    desk.until("the files", |app| app.form.work.value.is_some());

    repository.write("secret.py", "3\n");
    desk.app.submit();
    desk.until("the new file", |app| !app.form.sending);
    assert_eq!(desk.app.form.work.value.as_ref().unwrap().files.len(), 2);
    assert!(
        desk.app
            .form
            .error
            .as_ref()
            .unwrap()
            .message
            .contains("changed")
    );
    assert!(desk.app.open.is_none());

    desk.app.submit();
    desk.until("the review", |app| app.open.is_some());
    let asked = desk.turul.stub.asked("/v1/reviews");
    let sent = asked
        .iter()
        .rfind(|request| request.method == "POST")
        .unwrap();
    assert_eq!(sent.json()["pending"].as_array().unwrap().len(), 2);
}

#[test]
fn a_form_that_is_wrong_is_not_sent() {
    let mut desk = signed_in();
    let asked = desk.turul.stub.requests().len();
    desk.app.form.change = "main".into();
    desk.app.submit();
    assert!(desk.app.form.error.is_some() && !desk.app.form.sending);
    assert_eq!(desk.turul.stub.requests().len(), asked);
}

#[test]
fn a_running_review_can_be_stopped() {
    let mut desk = signed_in();
    desk.turul.world().outcome = Outcome::Endless;
    desk.app.form.change = "102".into();
    desk.app.submit();
    desk.until("the review", |app| {
        app.open.as_ref().is_some_and(|open| open.is_running())
    });
    let id = desk.app.open.as_ref().unwrap().id;
    desk.app.ask(Question::Cancel(id));
    desk.app.confirm();
    desk.until("the end", finished);
    assert_eq!(desk.review_state(), Some(ReviewState::Cancelled));
    desk.app.ask(Question::Cancel(id));
    desk.app.confirm();
    desk.until("a problem", |app| {
        app.notice.as_ref().is_some_and(|n| n.is_problem)
    });
}

// --- looking at reviews ----------------------------------------------------------------

#[test]
fn a_review_that_may_not_be_seen_any_more_takes_its_parts_along() {
    let mut desk = signed_in();
    desk.app.show(FINISHED.parse().unwrap());
    desk.until("the review", finished);
    desk.app.need(Section::Diff);
    desk.until("the diff", |app| {
        app.open.as_ref().unwrap().diff.value.is_some()
    });
    let call = format!("GET /v1/reviews/{FINISHED}");
    desk.turul
        .world()
        .answer(&call, Answer::error(403, "denied", "not any more"));
    desk.app.refresh_review();
    desk.until("the refusal", |app| {
        app.open.as_ref().unwrap().review.error.is_some()
    });
    let open = desk.app.open.as_ref().unwrap();
    assert!(open.review.value.is_none() && open.diff.value.is_none());

    desk.app.show(WITHHELD.parse().unwrap());
    desk.until("the row", finished);
    assert!(!desk.app.open.as_ref().unwrap().has_result());
}

#[test]
fn an_outage_keeps_what_is_known_and_passes() {
    let mut desk = signed_in();
    desk.turul
        .world()
        .answer("GET /v1/reviews", Answer::error(503, "unavailable", "away"));
    desk.app.refresh_history();
    desk.until("the failure", |app| app.history.error.is_some());
    assert_eq!(desk.app.history.value.as_ref().unwrap().len(), 3);
    desk.turul.world().instead.clear();
    desk.until("the end of it", |app| app.history.error.is_none());
}

#[test]
fn an_outage_does_not_show_one_file_as_another() {
    let mut desk = signed_in();
    desk.app.show(FINISHED.parse().unwrap());
    desk.until("the review", finished);
    desk.app.need(Section::Diff);
    desk.until("a file", |app| app.open.as_ref().unwrap().has_file());
    let call = format!("GET /v1/reviews/{FINISHED}/diff");
    let outage = Answer::error(503, "unavailable", "away");
    desk.turul.world().answer(&call, outage);
    let (orders, startup) = (Text::from("orders"), Text::from("src/Startup.cs"));
    desk.app.show_file(Some(orders), Some(startup));
    let open = desk.app.open.as_ref().unwrap();
    assert!(open.file_index() == Some(1) && !open.has_file());
    desk.until("the failure", |app| {
        app.open.as_ref().unwrap().diff.error.is_some()
    });
    assert!(desk.app.open.as_ref().unwrap().diff.value.is_none());
}

#[test]
fn a_late_answer_does_not_replace_a_newer_one() {
    let mut desk = signed_in();
    let call = format!("GET /v1/reviews/{FINISHED}");
    let slow = Answer::error(404, "not_found", "late").after(Duration::from_millis(400));
    desk.turul.world().answer(&call, slow);
    desk.app.show(FINISHED.parse().unwrap());
    desk.app.show(FAILED.parse().unwrap());
    desk.until("the second review", finished);
    std::thread::sleep(Duration::from_millis(500));
    desk.app.update();
    assert_eq!(desk.review_state(), Some(ReviewState::Failed));
}

#[test]
fn older_reviews_stay_when_the_newest_are_fetched_again() {
    let mut desk = signed_in();
    let row = |number: usize| {
        json!({"id": format!("{number:08x}-0000-4000-8000-000000000000"), "profile": "backend",
            "title": format!("Review {number}"), "state": "completed", "findings": 0,
            "created_at": "2026-03-04T05:06:07Z", "finished_at": "2026-03-04T05:07:07Z",
            "failure": null, "withheld": false})
    };
    desk.turul.world().reviews = (0..120).rev().map(row).collect();
    desk.app.refresh_history();
    desk.until("a page", |app| app.next.is_some() && !app.history.loading);
    desk.app.more_history();
    desk.until("two pages", |app| {
        app.history.value.as_ref().unwrap().len() == 100
    });
    desk.app.refresh_history();
    desk.until("the answer", |app| !app.history.loading);
    assert_eq!(desk.app.history.value.as_ref().unwrap().len(), 100);
    desk.app.more_history();
    desk.until("the rest", |app| app.next.is_none() && !app.history.loading);
    let rows = desk.app.history.value.as_ref().unwrap();
    let mut ids: Vec<_> = rows.iter().map(|row| row.id).collect();
    ids.dedup();
    assert_eq!(ids.len(), 120);
}

#[test]
fn whoever_draws_is_woken_for_every_answer() {
    static WOKEN: AtomicU32 = AtomicU32::new(0);
    let turul = Turul::start();
    let client = client(&turul, Arc::new(MemoryStore::default()));
    let mut app = App::new(client, || {
        WOKEN.fetch_add(1, Ordering::Relaxed);
    });
    let start = Instant::now();
    while WOKEN.load(Ordering::Relaxed) == 0 {
        assert!(start.elapsed() < Duration::from_secs(20));
        std::thread::sleep(Duration::from_millis(5));
    }
    assert!(app.update());
    app.close();
}
