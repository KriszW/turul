//! The interface on a pretend terminal of 80 by 24, with a pretend server behind it.

use std::sync::Arc;

use ratatui::Terminal;
use ratatui::backend::TestBackend;
use turul_sdk::text::is_hostile;
use turul_sdk::{MemoryStore, Server};
use turul_testkit::turul::{Consent, FINISHED, Outcome};
use turul_testkit::{Answer, Repository, Turul};

use super::*;

struct Desk {
    turul: Turul,
    ui: Ui,
    terminal: Terminal<TestBackend>,
}

fn desk() -> Desk {
    let turul = Turul::start();
    let store = Arc::new(MemoryStore::default());
    let client = Client::new(Server::new(turul.url(), None).unwrap(), store);
    let terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
    let ui = Ui::new(App::new(client, || ()));
    Desk {
        turul,
        ui,
        terminal,
    }
}

fn signed_in() -> Desk {
    let mut desk = desk();
    desk.sees("Press Enter to sign in");
    desk.press(KeyCode::Enter);
    desk.sees("6f1c0d52");
    desk
}

impl Desk {
    fn press(&mut self, code: KeyCode) {
        self.key(code, KeyModifiers::NONE);
    }

    fn key(&mut self, code: KeyCode, modifiers: KeyModifiers) {
        self.ui.event(Event::Key(KeyEvent::new(code, modifiers)));
    }

    fn types(&mut self, text: &str) {
        text.chars().for_each(|c| self.press(KeyCode::Char(c)));
    }

    /// What is on the screen now, line by line.
    fn screen(&mut self) -> String {
        self.ui.update();
        self.terminal.draw(|frame| self.ui.draw(frame)).unwrap();
        let buffer = self.terminal.backend().buffer();
        let width = usize::from(buffer.area.width);
        let rows = buffer.content().chunks(width);
        let rows = rows.map(|row| row.iter().map(|cell| cell.symbol()).collect::<String>());
        let screen: String = rows.map(|row| row.trim_end().to_owned() + "\n").collect();
        assert!(
            !screen.chars().any(|c| c != '\n' && is_hostile(c)),
            "{screen:?}"
        );
        screen
    }

    fn resize(&mut self, width: u16, height: u16) {
        self.terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
    }

    #[track_caller]
    fn until(&mut self, what: &str, holds: impl Fn(&Ui, &str) -> bool) -> String {
        let start = Instant::now();
        loop {
            let screen = self.screen();
            if holds(&self.ui, &screen) {
                return screen;
            }
            let waited = start.elapsed();
            assert!(waited < Duration::from_secs(20), "never {what}:\n{screen}");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// Waits until `text` is on the screen.
    #[track_caller]
    fn sees(&mut self, text: &str) -> String {
        self.until(text, |_, screen| screen.contains(text))
    }

    /// Waits until `text` is not on the screen any more.
    #[track_caller]
    fn loses(&mut self, text: &str) -> String {
        self.until(&format!("without {text}"), |_, screen| {
            !screen.contains(text)
        })
    }
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_the_page_and_the_code() {
    let mut desk = desk();
    desk.sees("Press Enter to sign in");
    desk.turul.world().consent = Consent::Wait;
    desk.press(KeyCode::Enter);
    let screen = desk.sees("WDJB-MJHT");
    assert!(screen.contains("/login/approve\n") || screen.contains("/login/approve "));
    desk.press(KeyCode::Esc);
    assert!(!desk.screen().contains("WDJB-MJHT"));

    desk.turul.world().consent = Consent::Agree;
    desk.press(KeyCode::Enter);
    let screen = desk.sees("6f1c0d52");
    assert!(screen.contains("alice at http://127.0.0.1"), "{screen}");
}

#[test]
fn a_typed_token_is_never_on_the_screen() {
    let mut desk = desk();
    desk.turul.world().by_token = true;
    desk.turul.world().allow("handed-out");
    desk.sees("the token that its administrator gave you");
    desk.types("wrong-q?");
    assert!(desk.screen().contains("\u{2022}".repeat(8).as_str()));
    assert!(!desk.screen().contains("wrong"));
    desk.press(KeyCode::Enter);
    desk.sees("is not valid");
    desk.ui.event(Event::Paste("handed-out\r\n".into()));
    assert!(!desk.screen().contains("handed"));
    desk.press(KeyCode::Enter);
    desk.sees("6f1c0d52");
}

#[test]
fn signing_out_is_asked_about() {
    let mut desk = signed_in();
    desk.press(KeyCode::Char('o'));
    desk.sees("Are you sure?");
    desk.press(KeyCode::Char('n'));
    assert!(!desk.screen().contains("Are you sure?"));
    desk.press(KeyCode::Char('o'));
    desk.press(KeyCode::Char('y'));
    desk.sees("You have signed out.");
}

// --- accounts --------------------------------------------------------------------------

#[test]
fn accounts_are_linked_with_one_sign_in_and_typed_credentials() {
    let mut desk = signed_in();
    desk.press(KeyCode::Char('a'));
    desk.sees("work-items");
    desk.press(KeyCode::Char('m'));
    desk.sees("Link personal");
    desk.types("personal-credential");
    assert!(!desk.screen().contains("personal-credential"));
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Link cloud");
    assert!(screen.contains("Access key ID"), "{screen}");
    // The first field of a key pair is a name and may be seen, the second may not.
    desk.types("AKIAIOSFODNN7EXAMPLE");
    desk.press(KeyCode::Enter);
    desk.types("cloud-secret");
    let screen = desk.screen();
    assert!(screen.contains("AKIAIOSFODNN7EXAMPLE"), "{screen}");
    assert!(!screen.contains("cloud-secret"));
    desk.press(KeyCode::Enter);
    desk.press(KeyCode::Enter);
    desk.sees("need a secret access key and a session token");
    desk.types("cloud-session");
    assert!(!desk.screen().contains("cloud-session"));
    desk.press(KeyCode::Enter);
    desk.until("everything linked", |ui, screen| {
        ui.app.typing.is_none() && !screen.contains("not linked")
    });
    assert_eq!(desk.turul.stub.asked("/provider/device").len(), 1);
}

#[test]
fn a_refused_credential_can_be_typed_again() {
    let mut desk = signed_in();
    desk.press(KeyCode::Char('a'));
    desk.sees("personal");
    desk.press(KeyCode::End);
    desk.press(KeyCode::Up);
    desk.press(KeyCode::Enter);
    desk.sees("Link personal");
    desk.press(KeyCode::Enter);
    desk.sees("Token");
    let call = "PUT /v1/accounts/personal";
    let refusal = Answer::error(403, "provider_denied", "the provider refused this token");
    desk.turul.world().answer(call, refusal);
    desk.types("bad");
    desk.press(KeyCode::Enter);
    desk.sees("refused this");
    desk.turul.world().instead.clear();
    desk.types("good");
    desk.press(KeyCode::Enter);
    desk.sees("anthropic (model)        linked");
    desk.press(KeyCode::Char('c'));
    desk.sees("personal works.");
    desk.press(KeyCode::Char('u'));
    desk.sees("Are you sure?");
}

// --- asking for reviews ----------------------------------------------------------------

#[test]
fn a_change_is_reviewed_and_watched() {
    let mut desk = signed_in();
    desk.press(KeyCode::Char('n'));
    desk.sees("backend");
    desk.press(KeyCode::Right);
    desk.sees("rules-only");
    desk.press(KeyCode::Tab);
    desk.types("wrong..");
    desk.press(KeyCode::Enter);
    desk.sees("both sides of the dots");
    desk.key(KeyCode::Char('u'), KeyModifiers::CONTROL);
    desk.types("102");
    desk.press(KeyCode::Tab);
    desk.types("SHOP-7");
    desk.press(KeyCode::Enter);
    let screen = desk.sees("2 findings, 4 gaps");
    assert!(screen.contains("Change 102"), "{screen}");
    let sent = desk.turul.stub.asked("/v1/reviews");
    let sent = sent
        .iter()
        .find(|request| request.method == "POST")
        .unwrap();
    assert_eq!(sent.json()["profile"], "rules-only");
    assert_eq!(sent.json()["selection"]["change"], 102);
    assert_eq!(sent.json()["tickets"][0], "SHOP-7");
}

#[test]
fn a_running_review_is_stopped_after_a_question() {
    let mut desk = signed_in();
    desk.turul.world().outcome = Outcome::Endless;
    desk.press(KeyCode::Char('n'));
    desk.sees("backend");
    desk.press(KeyCode::Tab);
    desk.types("101");
    desk.press(KeyCode::Enter);
    desk.sees("Result    running");
    desk.press(KeyCode::Char('x'));
    desk.sees("Are you sure?");
    desk.press(KeyCode::Char('y'));
    desk.sees("cancelled");
}

#[test]
fn local_files_are_listed_before_they_are_sent() {
    let repository = Repository::new(&[("src/a.cs", "one\n"), ("gone.cs", "text\n")]);
    repository.write("src/a.cs", "two\n");
    repository.write("src/new.cs", "new\n");
    repository.write("image.png", "\0binary");
    std::fs::remove_file(repository.path().join("gone.cs")).unwrap();
    let mut desk = signed_in();
    desk.press(KeyCode::Char('n'));
    desk.sees("backend");
    for _ in 0..4 {
        desk.press(KeyCode::Tab);
    }
    desk.ui.app.form.repository = repository.path().display().to_string();
    desk.press(KeyCode::Char(' '));
    let screen = desk.sees("3 local files");
    for line in [
        "- added    src/new.cs",
        "- deleted  gone.cs",
        "- modified src/a.cs",
        "- not sent: image.png",
    ] {
        assert!(screen.contains(line), "{line}: {screen}");
    }

    // Work that changed in between is shown again and not sent unseen.
    repository.write("src/late.cs", "late\n");
    desk.press(KeyCode::Enter);
    desk.sees("The local files have changed");
    let screen = desk.sees("4 local files");
    assert!(screen.contains("src/late.cs"), "{screen}");
    let posts = |desk: &Desk| {
        let asked = desk.turul.stub.asked("/v1/reviews");
        asked
            .into_iter()
            .filter(|r| r.method == "POST")
            .collect::<Vec<_>>()
    };
    assert!(posts(&desk).is_empty());
    desk.press(KeyCode::Enter);
    desk.sees("2 findings, 4 gaps");
    assert_eq!(
        posts(&desk)[0].json()["pending"].as_array().unwrap().len(),
        4
    );
}

// --- one review ------------------------------------------------------------------------

#[test]
fn every_part_of_a_review_can_be_reached() {
    let mut desk = signed_in();
    desk.press(KeyCode::Enter);
    let screen = desk.sees("2 findings, 4 gaps in what was looked at");
    assert!(screen.contains("- concurrency review by reviewer failed"));
    for (key, text) in [
        ('2', "signal: A possible race that nobody settled"),
        ('3', "builds: the build server did not answer"),
        ('4', "src/OrdersController.cs (modified, 1 finding)"),
        ('5', "Points here"),
        ('6', "names_paths_and_source_withheld"),
        ('7', "these numbers are too low"),
        ('1', "Limits: what this review could not know"),
    ] {
        desk.press(KeyCode::Char(key));
        if key == '6' {
            desk.sees("Only this may reach a coding agent");
            desk.press(KeyCode::End);
        }
        desk.sees(text);
    }
    desk.press(KeyCode::BackTab);
    desk.sees("not an invoice");
    desk.press(KeyCode::Esc);
    desk.sees("REVIEW   ASKED");
}

#[test]
fn a_finding_leads_to_its_code() {
    let mut desk = signed_in();
    desk.press(KeyCode::Enter);
    desk.press(KeyCode::Char('2'));
    desk.sees("1. CRITICAL");
    desk.press(KeyCode::Down);
    desk.press(KeyCode::Down);
    let screen = desk.sees("3. HIGH");
    assert!(screen.contains("signal"), "{screen}");
    desk.press(KeyCode::Home);
    desk.press(KeyCode::Up);
    desk.press(KeyCode::Up);
    desk.press(KeyCode::Enter);
    let screen = desk.sees("file 1 of 2");
    assert!(screen.contains("* finding: The storefront calls a removed endpoint"));
    let asked = desk
        .turul
        .stub
        .asked(&format!("/v1/reviews/{FINISHED}/diff"));
    let last = asked.last().unwrap();
    assert_eq!(
        last.field("path").as_deref(),
        Some("src/OrdersController.cs")
    );
    assert_eq!(last.field("source").as_deref(), Some("orders"));

    desk.press(KeyCode::Char('n'));
    desk.sees("file 2 of 2: src/Startup.cs");
    desk.press(KeyCode::Char('n'));
    desk.sees("file 1 of 2");
    desk.press(KeyCode::Char('p'));
    desk.sees("file 2 of 2");
    desk.press(KeyCode::Char('s'));
    desk.sees("storefront  file 1 of 2");
}

#[test]
fn the_graph_can_be_centred_on_a_node() {
    let mut desk = signed_in();
    desk.press(KeyCode::Enter);
    desk.press(KeyCode::Char('5'));
    desk.sees("Points here");
    desk.press(KeyCode::Down);
    desk.sees("Points to");
    let last = |desk: &Desk| {
        let asked = desk
            .turul
            .stub
            .asked(&format!("/v1/reviews/{FINISHED}/graph"));
        let last = asked.last().unwrap();
        (last.field("focus"), last.field("depth"))
    };
    desk.press(KeyCode::Enter);
    desk.sees("within 2 steps of one node");
    assert_eq!(last(&desk), (Some("n2".into()), Some("2".into())));
    for _ in 0..9 {
        desk.press(KeyCode::Char('+'));
    }
    desk.sees("within 6 steps");
    for _ in 0..9 {
        desk.press(KeyCode::Char('-'));
    }
    desk.sees("within 1 step of");
    desk.press(KeyCode::Char('0'));
    let screen = desk.sees("3 nodes");
    assert!(!screen.contains("within"), "{screen}");
    assert_eq!(last(&desk).0, None);
}

#[test]
fn failed_and_withheld_reviews_say_so() {
    let mut desk = signed_in();
    desk.press(KeyCode::Down);
    desk.press(KeyCode::Enter);
    desk.sees("denied access");
    desk.press(KeyCode::Char('2'));
    let screen = desk.screen();
    assert!(
        !screen.contains("0 findings") && !screen.contains("No findings"),
        "{screen}"
    );
    desk.press(KeyCode::Esc);

    let screen = desk.sees("(title withheld)");
    assert!(!screen.contains("0 findings"), "{screen}");
    desk.press(KeyCode::Down);
    desk.press(KeyCode::Enter);
    let screen = desk.sees("withheld");
    assert!(!screen.contains("0 findings"), "{screen}");
}

// --- trouble ---------------------------------------------------------------------------

#[test]
fn a_slow_server_does_not_hold_up_the_keys() {
    let mut desk = signed_in();
    let call = format!("GET /v1/reviews/{FINISHED}");
    let late = Answer::error(503, "unavailable", "too busy").after(Duration::from_secs(3));
    desk.turul.world().answer(&call, late);
    let start = Instant::now();
    desk.press(KeyCode::Enter);
    desk.sees("Loading");
    desk.press(KeyCode::Esc);
    desk.press(KeyCode::Char('?'));
    desk.sees("Any key closes this.");
    assert!(start.elapsed() < Duration::from_secs(2));
}

#[test]
fn an_outage_is_told_and_passes() {
    let mut desk = signed_in();
    let outage = Answer::error(503, "unavailable", "the database is away");
    desk.turul.world().answer("GET /v1/reviews", outage);
    desk.press(KeyCode::Char('r'));
    let screen = desk.sees("Not up to date. The database is away.");
    assert!(screen.contains("6f1c0d52"), "{screen}");
    desk.turul.world().instead.clear();
    desk.press(KeyCode::Char('r'));
    desk.loses("Not up to date");
}

#[test]
fn a_server_that_is_away_can_be_tried_again() {
    let mut desk = desk();
    let outage = Answer::error(503, "unavailable", "starting");
    desk.turul.world().answer("GET /v1/auth", outage);
    desk.ui.app.check_sign_in();
    desk.sees("try again");
    desk.turul.world().instead.clear();
    desk.press(KeyCode::Char('r'));
    desk.sees("Press Enter to sign in");
}

#[test]
fn only_the_right_keys_leave() {
    let mut desk = signed_in();
    let mut release = KeyEvent::from(KeyCode::Char('q'));
    release.kind = KeyEventKind::Release;
    desk.ui.event(Event::Key(release));
    desk.press(KeyCode::Char('n'));
    desk.press(KeyCode::Tab);
    desk.types("q?");
    assert!(!desk.ui.done && !desk.ui.help);
    assert_eq!(desk.ui.app.form.change, "q?");
    desk.key(KeyCode::Char('c'), KeyModifiers::CONTROL);
    assert!(desk.ui.done);
}

#[test]
fn every_screen_can_be_drawn_at_any_size() {
    let mut desk = signed_in();
    let sizes = [
        (1, 1),
        (7, 3),
        (20, 5),
        (40, 12),
        (79, 23),
        (200, 60),
        (80, 24),
    ];
    let draw = |desk: &mut Desk| {
        for (width, height) in sizes {
            desk.resize(width, height);
            desk.screen();
        }
    };
    draw(&mut desk);
    for place in ['n', 'a'] {
        desk.press(KeyCode::Char(place));
        draw(&mut desk);
        desk.press(KeyCode::Char('?'));
        draw(&mut desk);
        desk.press(KeyCode::Esc);
        desk.press(KeyCode::Esc);
    }
    desk.press(KeyCode::Enter);
    desk.sees("2 findings, 4 gaps");
    for section in '1'..='7' {
        desk.press(KeyCode::Char(section));
        desk.loses("Loading");
        draw(&mut desk);
        desk.press(KeyCode::End);
        draw(&mut desk);
        desk.press(KeyCode::Right);
        draw(&mut desk);
    }
}
