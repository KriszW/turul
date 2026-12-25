//! What is on the screen.

use ratatui::Frame;
use ratatui::layout::{Constraint, Layout, Position, Rect};
use ratatui::style::{Style, Stylize};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Clear, Paragraph};
use turul_sdk::app::{Gate, Section, unfinished};
use turul_sdk::describe::{count, short, when};
use turul_sdk::git::{Change, Uncommitted};
use turul_sdk::models::{ReviewState, Severity};
use turul_sdk::text::clean_line;
use turul_sdk::{Text, models};
use unicode_width::UnicodeWidthStr;

use super::text::{fit, wrap};
use super::{Input, Place, Ui};

type Keys = &'static [(&'static str, &'static str)];

const REVIEWS: Keys = &[
    ("Enter", "open"),
    ("n", "new review"),
    ("a", "accounts"),
    ("x", "stop"),
    ("r", "refresh"),
    ("o", "sign out"),
    ("q", "quit"),
];
const ACCOUNTS: Keys = &[
    ("Enter", "link"),
    ("m", "link all missing"),
    ("t", "type"),
    ("c", "check"),
    ("u", "unlink"),
    ("Esc", "back"),
    ("C", "check all linked"),
    ("r", "refresh"),
    ("n", "new review"),
    ("q", "quit"),
];
const FORM: Keys = &[
    ("Enter", "send"),
    ("Tab", "next field"),
    ("Esc", "back"),
    ("Ctrl-R", "read again"),
    ("PgDn PgUp", "files"),
    ("Ctrl-L", "link accounts"),
    ("Ctrl-U", "clear field"),
];
const SECTIONS: Keys = &[
    ("Tab 1-7", "part"),
    ("\u{2191}\u{2193} PgUp PgDn", "scroll"),
    ("x", "stop"),
    ("r", "refresh"),
    ("Esc", "back"),
];
const FINDINGS: Keys = &[
    ("Tab 1-7", "part"),
    ("\u{2191}\u{2193}", "choose"),
    ("Enter", "code"),
    ("PgUp PgDn", "scroll"),
    ("r", "refresh"),
    ("Esc", "back"),
];
const DIFF: Keys = &[
    ("Tab 1-7", "part"),
    ("n p", "file"),
    ("s", "source"),
    ("f", "finding"),
    ("\u{2190}\u{2192}", "sideways"),
    ("Esc", "back"),
    ("\u{2191}\u{2193} PgUp PgDn", "scroll"),
    ("r", "refresh"),
];
const GRAPH: Keys = &[
    ("Tab 1-7", "part"),
    ("\u{2191}\u{2193}", "choose"),
    ("Enter", "centre"),
    ("0", "all"),
    ("+ -", "depth"),
    ("Esc", "back"),
    ("\u{2190}\u{2192}", "scroll links"),
    ("r", "refresh"),
];

/// How wide the names of fields are.
const NAME: u16 = 18;

pub fn severity(severity: Severity) -> Span<'static> {
    let style = match severity {
        Severity::Critical => Style::new().red().bold(),
        Severity::High => Style::new().red(),
        Severity::Medium => Style::new().yellow(),
        Severity::Low => Style::new().cyan(),
    };
    let name = severity.as_str().to_uppercase();
    Span::styled(format!("{name:<9}"), style)
}

/// A list with one selected row, which is always in view.
pub struct Rows {
    length: usize,
    selected: usize,
}

impl Rows {
    pub fn new(length: usize, selected: usize) -> Self {
        Self { length, selected }
    }

    pub fn draw(&self, frame: &mut Frame, area: Rect, row: impl Fn(usize) -> Line<'static>) {
        let height = usize::from(area.height);
        // The selected row stays in the middle, except at both ends.
        let last = self.length.saturating_sub(height);
        let first = self.selected.saturating_sub(height / 2).min(last);
        for (place, index) in area.rows().zip(first..self.length) {
            let mut line = row(index);
            if index == self.selected {
                let rest = usize::from(area.width).saturating_sub(line.width());
                line.push_span(" ".repeat(rest));
                line = line.reversed();
            }
            frame.render_widget(line, place);
        }
    }
}

fn colour(state: ReviewState, findings: Option<u64>) -> Style {
    match (state, findings) {
        (ReviewState::Queued | ReviewState::Running, _) => Style::new().cyan(),
        (ReviewState::Completed, Some(0)) => Style::new().green(),
        (ReviewState::Completed, _) => Style::new().yellow(),
        (ReviewState::Failed | ReviewState::Interrupted | ReviewState::Cancelled, _) => {
            Style::new().red()
        }
    }
}

impl Ui {
    pub fn draw(&mut self, frame: &mut Frame) {
        let width = usize::from(frame.area().width);
        let mut notice = Vec::new();
        if let Some(note) = &self.app.notice {
            let style = if note.is_problem {
                Style::new().red()
            } else {
                Style::new().green()
            };
            notice = wrap(vec![Line::styled(note.text.clone(), style)], width);
            notice.truncate(4);
        }
        let [top, _, body, bottom, keys] = Layout::vertical([
            Constraint::Length(1),
            Constraint::Length(1),
            Constraint::Min(0),
            Constraint::Length(notice.len() as u16),
            Constraint::Length(1),
        ])
        .areas(frame.area());
        frame.render_widget(self.top_line(width), top);
        frame.render_widget(Paragraph::new(notice), bottom);
        frame.render_widget(self.key_line(width), keys);

        if !matches!(self.app.gate, Gate::Open(_)) {
            self.draw_gate(frame, body);
        } else if self.look.is_some() {
            self.draw_review(frame, body);
        } else {
            match self.place {
                Place::Reviews => self.draw_history(frame, body),
                Place::NewReview => self.draw_form(frame, body),
                Place::Accounts => self.draw_accounts(frame, body),
            }
        }
        self.draw_dialog(frame);
    }

    fn top_line(&self, width: usize) -> Line<'static> {
        let place = match (&self.app.gate, &self.look, self.place) {
            (Gate::Open(_), Some(look), _) => format!("Review {}", short(look.id)),
            (Gate::Open(_), _, Place::Reviews) => "Reviews".into(),
            (Gate::Open(_), _, Place::NewReview) => "New review".into(),
            (Gate::Open(_), _, Place::Accounts) => "Accounts".into(),
            _ => "Sign in".into(),
        };
        let left = format!("Turul  {place}");
        let mut right = clean_line(self.app.server());
        if let Gate::Open(me) = &self.app.gate {
            right = format!("{} at {right}", me.subject.line());
        }
        if let Some(work) = self.app.history.value.as_deref().and_then(unfinished) {
            right = format!("{work}  {right}");
        }
        let room = width.saturating_sub(left.width() + 2);
        let right = fit(&right, right.width().min(room));
        let gap = width.saturating_sub(left.width() + right.width());
        Line::from(vec![
            Span::from(left).bold(),
            Span::from(" ".repeat(gap)),
            Span::from(right).dim(),
        ])
    }

    fn keys(&self) -> Keys {
        if self.app.question.is_some() {
            return &[("y", "yes"), ("n", "no")];
        }
        if let Some(typing) = &self.app.typing {
            return if typing.account.accepts.len() > 1 {
                &[
                    ("Enter", "go on"),
                    ("Ctrl-T", "other kind"),
                    ("Esc", "stop"),
                ]
            } else {
                &[("Enter", "go on"), ("Esc", "stop")]
            };
        }
        if self.app.agreement.is_some() {
            return &[("o", "open the page"), ("Esc", "stop")];
        }
        match (&self.app.gate, &self.look, self.place) {
            (Gate::Checking, ..) => &[("q", "quit")],
            (Gate::SignedOut, ..) => &[("Enter", "sign in"), ("Esc", "quit")],
            (Gate::Failed(_), ..) => &[("r", "try again"), ("q", "quit")],
            (_, Some(look), _) => match look.section {
                Section::Findings => FINDINGS,
                Section::Diff => DIFF,
                Section::Graph => GRAPH,
                _ => SECTIONS,
            },
            (.., Place::Reviews) => REVIEWS,
            (.., Place::NewReview) => FORM,
            (.., Place::Accounts) => ACCOUNTS,
        }
    }

    /// Whether `?` shows help here, and is not part of what the person types.
    fn has_help(&self) -> bool {
        let is_covered = self.app.question.is_some()
            || self.app.typing.is_some()
            || self.app.agreement.is_some();
        matches!(self.app.gate, Gate::Open(_))
            && !is_covered
            && (self.look.is_some()
                || self.place != Place::NewReview
                || matches!(self.input, Input::Profile | Input::Uncommitted))
    }

    fn key_line(&self, width: usize) -> Line<'static> {
        let mut line = Line::default();
        let help = if self.has_help() { 8 } else { 0 };
        for (key, does) in self.keys() {
            if line.width() + key.width() + does.width() + 3 + help > width {
                break;
            }
            if !line.spans.is_empty() {
                line.push_span("  ");
            }
            line.push_span(Span::from(*key).bold());
            line.push_span(format!(" {does}"));
        }
        if self.has_help() {
            line.push_span(Span::from("  ?").bold());
            line.push_span(" help");
        }
        line
    }

    // --- places -----------------------------------------------------------------------

    fn draw_gate(&self, frame: &mut Frame, area: Rect) {
        let server = clean_line(self.app.server());
        let away = Line::from(format!("You are not signed in to {server}."));
        let lines = match &self.app.gate {
            Gate::Failed(error) => vec![Line::from(error.sentence()).red()],
            Gate::SignedOut if self.app.takes_token => vec![
                away,
                Line::default(),
                Line::from("Type or paste the token that its administrator gave you."),
            ],
            Gate::SignedOut => vec![
                away,
                Line::default(),
                Line::from("Press Enter to sign in with a browser on any device."),
            ],
            _ => vec![Line::from(format!("Asking {server}\u{2026}"))],
        };
        let lines = wrap(lines, area.width.into());
        let row = area.y + lines.len() as u16 + 1;
        frame.render_widget(Paragraph::new(lines), area);
        if matches!(self.app.gate, Gate::SignedOut) && self.app.takes_token {
            let line = Rect::new(area.x, row, area.width, 1).intersection(area);
            self.draw_field(frame, line, "Token", &self.token, true, true);
        }
    }

    /// A line of text with its name. Secrets show only how long they are.
    fn draw_field(
        &self,
        frame: &mut Frame,
        area: Rect,
        name: &str,
        value: &str,
        is_secret: bool,
        has_focus: bool,
    ) {
        if area.width <= NAME + 1 || area.height == 0 {
            return;
        }
        let room = usize::from(area.width - NAME - 1);
        let shown = if is_secret {
            "\u{2022}".repeat(value.chars().count())
        } else {
            clean_line(value)
        };
        let before: String = shown.chars().take(self.cursor).collect();
        let hidden = if has_focus {
            before.width().saturating_sub(room)
        } else {
            0
        };
        let name = Span::from(fit(name, NAME.into()));
        let line = Line::from(vec![
            if has_focus { name.bold() } else { name },
            Span::from(super::text::part(&shown, hidden, room)).underlined(),
        ]);
        frame.render_widget(line, area);
        if has_focus {
            let column = area.x + NAME + (before.width() - hidden) as u16;
            frame.set_cursor_position(Position::new(column, area.y));
        }
    }

    fn draw_history(&mut self, frame: &mut Frame, area: Rect) {
        let width = usize::from(area.width);
        let history = &self.app.history;
        let mut head = Vec::new();
        if let Some(note) = history.note() {
            head.push(Line::from(note).yellow());
        }
        if history.value.as_ref().is_some_and(Vec::is_empty) {
            head.push(Line::from(
                "There are no reviews yet. Press n to ask for one.",
            ));
        }
        let accounts = self.app.accounts.value.as_deref().unwrap_or_default();
        if !accounts.is_empty() && accounts.iter().all(|account| !account.linked) {
            head.push(Line::from("No account is linked yet. Press a to link them.").yellow());
        }
        let head = wrap(head, width);
        let [top, names, list, more] = Layout::vertical([
            Constraint::Length(head.len() as u16),
            Constraint::Length(1),
            Constraint::Min(0),
            Constraint::Length(u16::from(self.app.next.is_some())),
        ])
        .areas(area);
        frame.render_widget(Paragraph::new(head), top);
        // The title and the result share what the other columns leave.
        let rest = width.saturating_sub(8 + 16 + 10 + 4);
        let result = rest * 45 / 100;
        let columns = |cells: [&str; 4]| {
            format!(
                "{} {} {} {} ",
                fit(cells[0], 8),
                fit(cells[1], 16),
                fit(cells[2], 10),
                fit(cells[3], rest - result),
            )
        };
        let title = columns(["REVIEW", "ASKED", "PROFILE", "CHANGE"]) + "RESULT";
        frame.render_widget(Line::from(title).dim(), names);
        let rows = self.rows();
        Rows::new(rows.len(), self.row()).draw(frame, list, |index| {
            let row = &rows[index];
            let cells = [
                &short(row.id),
                &when(row.created_at),
                &row.profile.line(),
                &row.heading(),
            ];
            Line::from(vec![
                Span::from(columns(cells.map(String::as_str))),
                Span::styled(fit(&row.outcome(), result), colour(row.state, row.findings)),
            ])
        });
        frame.render_widget(Line::from("Go down for older reviews.").dim(), more);
        self.page = usize::from(list.height).max(1);
    }

    fn draw_accounts(&mut self, frame: &mut Frame, area: Rect) {
        let width = usize::from(area.width);
        let mut head = Vec::new();
        if let Some(note) = self.app.accounts.note() {
            head.push(Line::from(note).yellow());
        }
        let accounts = self.app.accounts.value.as_deref().unwrap_or_default();
        if self.app.accounts.value.is_some() && accounts.is_empty() {
            head.push(Line::from("This server needs no accounts."));
        }
        let mut foot = Vec::new();
        if let Some(account) = self.account() {
            let name = account.name.line();
            foot.push(if self.app.busy.contains(&account.name) {
                Line::from(format!("Asking about {name}\u{2026}"))
            } else {
                match self.app.checks.get(&account.name) {
                    Some(Ok(())) => Line::from(format!("{name} works.")).green(),
                    Some(Err(error)) => Line::from(format!("{name}: {}", error.sentence())).red(),
                    None => Line::from("Turul reads with your own accounts, as you."),
                }
            });
        }
        let (head, foot) = (wrap(head, width), wrap(foot, width));
        let [top, names, list, _, bottom] = Layout::vertical([
            Constraint::Length(head.len() as u16),
            Constraint::Length(1),
            Constraint::Max(accounts.len() as u16),
            Constraint::Length(1),
            Constraint::Min(1),
        ])
        .areas(area);
        frame.render_widget(Paragraph::new(head), top);
        frame.render_widget(Paragraph::new(foot), bottom);
        let rest = width.saturating_sub(16 + 24 + 3);
        let state = rest * 60 / 100;
        let columns = |cells: [&str; 4]| {
            format!(
                "{} {} {} {}",
                fit(cells[0], 16),
                fit(cells[1], 24),
                fit(cells[2], state),
                fit(cells[3], rest - state),
            )
        };
        let title = columns(["ACCOUNT", "FOR", "STATE", "LINKED BY"]);
        frame.render_widget(Line::from(title).dim(), names);
        let selected = self.account.min(accounts.len().saturating_sub(1));
        Rows::new(accounts.len(), selected).draw(frame, list, |index| {
            let account = &accounts[index];
            let cells = [
                &account.name.line(),
                &format!("{} ({})", account.kind.line(), account.purpose),
                &account.standing(),
                &account.way(),
            ];
            Line::from(columns(cells.map(String::as_str)))
        });
        self.page = usize::from(list.height).max(1);
    }

    fn draw_form(&mut self, frame: &mut Frame, area: Rect) {
        let width = usize::from(area.width);
        let form = &self.app.form;
        let profiles = self.app.profiles.value.as_deref().unwrap_or_default();
        let profile = profiles.iter().find(|p| *p.name.raw() == form.profile);

        let mut about = Vec::new();
        if let Some(note) = self.app.profiles.note() {
            about.push(Line::from(note).yellow());
        } else if profiles.is_empty() {
            about.push(Line::from("You may not use any profile.").yellow());
        }
        if let Some(profile) = profile {
            about.extend(describe_profile(profile));
        }
        let mut about = wrap(about, width);
        about.truncate(usize::from(area.height / 3));

        let mut foot = Vec::new();
        if form.sending {
            foot.push(Line::from("Sending\u{2026}").cyan());
        } else if let Some(error) = &form.error {
            foot.push(Line::from(error.sentence()).red());
        }
        let foot = wrap(foot, width);
        let [fields, _, text, _, files, bottom] = Layout::vertical([
            Constraint::Length(Input::ALL.len() as u16),
            Constraint::Length(1),
            Constraint::Length(about.len() as u16),
            Constraint::Length(1),
            Constraint::Min(0),
            Constraint::Length(foot.len() as u16),
        ])
        .areas(area);
        for (line, input) in fields.rows().zip(Input::ALL) {
            if input != Input::Repository || form.uncommitted {
                self.draw_input(frame, line, input, profiles.len());
            }
        }
        frame.render_widget(Paragraph::new(about), text);
        frame.render_widget(Paragraph::new(foot), bottom);

        if !form.uncommitted {
            let help = "A change is a number, or BASE..HEAD. Related changes look like \
                        storefront=12 billing=main..next. Tickets and related changes are \
                        optional.";
            let help = wrap(vec![Line::from(help).dim()], width);
            frame.render_widget(Paragraph::new(help), files);
            return;
        }
        let mut lines = Vec::new();
        if let Some(note) = form.work.note() {
            lines.push(Line::from(note).yellow());
        }
        if let Some(work) = &form.work.value {
            lines.extend(describe_work(work));
        }
        let lines = wrap(lines, width);
        let height = usize::from(files.height);
        self.files = self.files.min(lines.len().saturating_sub(height));
        let hidden = lines.len().saturating_sub(self.files + height);
        let mut shown: Vec<_> = lines.into_iter().skip(self.files).take(height).collect();
        if hidden > 0
            && let Some(last) = shown.last_mut()
        {
            let hidden = count(hidden as u64 + 1, "more line");
            *last = Line::from(format!("\u{2193} {hidden}; PgDn shows them")).dim();
        }
        frame.render_widget(Paragraph::new(shown), files);
        self.page = height.saturating_sub(1).max(1);
    }

    fn draw_input(&self, frame: &mut Frame, area: Rect, input: Input, profiles: usize) {
        let form = &self.app.form;
        let has_focus = self.input == input && self.app.typing.is_none();
        let (name, value) = match input {
            Input::Profile if profiles > 1 => {
                let name = clean_line(&form.profile);
                ("Profile", format!("\u{2190} {name} \u{2192}"))
            }
            Input::Profile => ("Profile", clean_line(&form.profile)),
            Input::Uncommitted => {
                let mark = if form.uncommitted { 'x' } else { ' ' };
                ("Uncommitted work", format!("[{mark}] send it along"))
            }
            Input::Repository if form.repository.is_empty() && !has_focus => {
                ("Local repository", "(where Turul was started)".into())
            }
            Input::Change | Input::Tickets | Input::Related | Input::Repository => {
                let (name, value) = match input {
                    Input::Change => ("Change", &form.change),
                    Input::Tickets => ("Tickets", &form.tickets),
                    Input::Related => ("Related changes", &form.related),
                    _ => ("Local repository", &form.repository),
                };
                return self.draw_field(frame, area, name, value, false, has_focus);
            }
        };
        let (name, value) = (Span::from(fit(name, NAME.into())), Span::from(value));
        let line = Line::from(if has_focus {
            vec![name.bold(), value.reversed()]
        } else {
            vec![name, value]
        });
        frame.render_widget(line, area);
    }

    // --- dialogs ----------------------------------------------------------------------

    fn draw_dialog(&self, frame: &mut Frame) {
        if self.help {
            let row = |key: &str, does: &str| {
                let key = Span::from(fit(key, 14)).bold();
                Line::from(vec![key, Span::from(does.to_owned())])
            };
            let mut lines: Vec<_> = self
                .keys()
                .iter()
                .map(|(key, does)| row(key, does))
                .collect();
            lines.push(row("Ctrl-C", "quit, from anywhere"));
            lines.push(Line::default());
            lines.push(Line::from("Any key closes this.").dim());
            dialog(frame, "Keys", lines);
        } else if let Some(question) = &self.app.question {
            let lines = vec![
                Line::from(question.to_string()),
                Line::default(),
                Line::from("Press y for yes or n for no."),
            ];
            dialog(frame, "Are you sure?", lines);
        } else if let Some(typing) = &self.app.typing {
            let mut lines = vec![
                Line::from(format!(
                    "Turul will use this {} credential as you.",
                    typing.kind
                )),
                Line::from("It goes to the server, which keeps it encrypted."),
            ];
            if typing.sending {
                lines.push(Line::from("Asking the provider\u{2026}").cyan());
            }
            if let Some(error) = &typing.error {
                lines.push(Line::from(error.sentence()).red());
            }
            lines.push(Line::default());
            let fields = typing.kind.fields();
            lines.extend(fields.iter().map(|_| Line::default()));
            let title = format!("Link {}", typing.account.name.line());
            let inside = dialog(frame, &title, lines);
            let first = usize::from(inside.height).saturating_sub(fields.len());
            for (index, (area, (name, is_secret))) in
                inside.rows().skip(first).zip(fields).enumerate()
            {
                let value = typing.values.get(index).map_or("", String::as_str);
                let has_focus = index == self.field && !typing.sending;
                self.draw_field(frame, area, name, value, *is_secret, has_focus);
            }
        } else if let Some(agreement) = &self.app.agreement {
            let lines = match &agreement.prompt {
                None => vec![Line::from("Asking for a code\u{2026}")],
                Some(prompt) => {
                    let mut lines = vec![
                        Line::from("Open this page on any device:"),
                        Line::from(clean_line(&prompt.page)),
                        Line::default(),
                        Line::from(vec![
                            Span::from("and enter the code "),
                            Span::from(clean_line(&prompt.code)).bold().reversed(),
                        ]),
                        Line::default(),
                    ];
                    if let Some(page) = &prompt.direct_page {
                        lines.push(Line::from("or open:"));
                        lines.push(Line::from(clean_line(page)));
                        lines.push(Line::default());
                    }
                    let minutes = count(prompt.lasts.as_secs().div_ceil(60), "minute");
                    lines.push(Line::from(format!("Waiting. The code lasts {minutes}.")).dim());
                    lines
                }
            };
            dialog(frame, &agreement.purpose, lines);
        }
    }
}

/// Draws a box over everything else and returns what is inside it.
fn dialog(frame: &mut Frame, title: &str, lines: Vec<Line<'static>>) -> Rect {
    let area = frame.area();
    let width = area.width.min(76);
    let room = usize::from(width.saturating_sub(4));
    let lines = wrap(lines, room);
    let height = (lines.len() as u16 + 2).min(area.height);
    let place = area.centered(Constraint::Length(width), Constraint::Length(height));
    let title = fit(title, title.width().min(room));
    let block = Block::bordered().title(Line::from(format!(" {title} ")).bold());
    let [_, inside, _] = Layout::horizontal([
        Constraint::Length(1),
        Constraint::Min(0),
        Constraint::Length(1),
    ])
    .areas(block.inner(place));
    frame.render_widget(Clear, place);
    frame.render_widget(block, place);
    frame.render_widget(Paragraph::new(lines), inside);
    inside
}

fn describe_profile(profile: &models::ProfileSummary) -> Vec<Line<'static>> {
    let names = |names: &[Text]| {
        let names: Vec<_> = names.iter().map(Text::line).collect();
        names.join(", ")
    };
    let mut lines = Vec::new();
    if !profile.description.is_empty() {
        lines.push(Line::from(profile.description.line()));
    }
    let mut reads = format!("Reviews {}", profile.source.line());
    if !profile.related.is_empty() {
        reads += &format!(" with {}", names(&profile.related));
    }
    if !profile.context.is_empty() {
        reads += &format!("; reads {}", names(&profile.context));
    }
    let models: Vec<_> = profile.reviewers.iter().map(|m| m.name.line()).collect();
    reads += &if models.is_empty() {
        "; rules only, no model".to_owned()
    } else {
        format!("; asks {}", models.join(", "))
    };
    if let Some(verifier) = &profile.verifier {
        reads += &format!("; {} checks what they say", verifier.name.line());
    }
    lines.push(Line::from(reads + ".").dim());
    if !profile.missing_accounts.is_empty() {
        let missing = names(&profile.missing_accounts);
        let text = format!("It needs accounts that are not linked: {missing}. Ctrl-L links them.");
        lines.push(Line::from(text).yellow());
    }
    lines
}

fn describe_work(work: &Uncommitted) -> Vec<Line<'static>> {
    let mut lines = vec![Line::from(format!(
        "{} on top of commit {}",
        count(work.files.len() as u64, "local file"),
        work.start.chars().take(10).collect::<String>()
    ))];
    if work.unpushed > 0 {
        let commits = count(work.unpushed as u64, "commit");
        lines.push(Line::from(format!(
            "They include {commits} that no remote has."
        )));
    }
    for skipped in &work.skipped {
        let (path, reason) = (skipped.path.line(), skipped.reason.line());
        lines.push(Line::from(format!("- not sent: {path}: {reason}")).yellow());
    }
    for file in &work.files {
        let from = match &file.change {
            Change::Renamed { from } => format!(" (was {})", from.line()),
            _ => String::new(),
        };
        let (change, path) = (file.change.name(), file.path.line());
        lines.push(Line::from(format!("- {change:<8} {path}{from}")));
    }
    lines
}
