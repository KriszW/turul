//! What is on the screen.

use ratatui::Frame;
use ratatui::layout::{Constraint, Layout, Position, Rect};
use ratatui::style::{Style, Stylize};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Clear, Paragraph};
use turul_sdk::app::{Form, Gate, unfinished};
use turul_sdk::describe::{NO_ACCOUNTS, short, wanted, when};
use turul_sdk::models::{JobState, ProfileSummary};
use turul_sdk::text::clean_line;
use unicode_width::UnicodeWidthStr;

use super::text::{Written, fit, part, wrap};
use super::{Focus, Place, Ui, View};

/// The keys that do something, the most important first, and what they do.
pub type Keys = Vec<(&'static str, &'static str)>;

/// The most rows that the field for a question gets.
const FIELD: usize = 5;

/// How wide the names of fields are.
pub const NAME: u16 = 18;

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

fn colour(state: JobState, statements: Option<u64>) -> Style {
    match (state, statements) {
        (JobState::Queued | JobState::Running, _) => Style::new().cyan(),
        (JobState::Completed, Some(0)) => Style::new().yellow(),
        (JobState::Completed, _) => Style::new().green(),
        (JobState::Failed | JobState::Interrupted | JobState::Cancelled, _) => Style::new().red(),
    }
}

/// Draws the part of a long text that was scrolled to, and marks when there is more.
pub fn scrolled(frame: &mut Frame, area: Rect, lines: Vec<Line<'static>>, view: &mut View) {
    let lines = wrap(lines, area.width.into());
    let height = usize::from(area.height);
    view.scroll = view.scroll.min(lines.len().saturating_sub(height));
    let more = lines.len() > view.scroll + height;
    let shown: Vec<_> = lines.into_iter().skip(view.scroll).take(height).collect();
    frame.render_widget(Paragraph::new(shown), area);
    if more && !area.is_empty() {
        let corner = Rect::new(area.right() - 1, area.bottom() - 1, 1, 1);
        frame.render_widget(Line::from("\u{2193}").reversed(), corner);
    }
}

/// What became of the question in a field.
pub fn sending(form: &Form) -> Vec<Line<'static>> {
    if form.sending {
        return vec![Line::from("Sending\u{2026}").cyan()];
    }
    let error = form.error.as_ref();
    let error = error.map(|error| Line::from(error.sentence()).red());
    let brings: Vec<_> = form.lookups.iter().map(wanted).collect();
    let brings = (!brings.is_empty())
        .then(|| Line::from(format!("Looks at this first: {}", brings.join("; "))).dim());
    error.into_iter().chain(brings).collect()
}

/// A line of text with its name. Secrets show only how long they are. With a cursor, the
/// part around it is shown.
pub fn draw_field(
    frame: &mut Frame,
    area: Rect,
    name: &str,
    value: &str,
    is_secret: bool,
    cursor: Option<usize>,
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
    let before: String = shown.chars().take(cursor.unwrap_or(0)).collect();
    let hidden = before.width().saturating_sub(room);
    let name = Span::from(fit(name, NAME.into()));
    let line = Line::from(vec![
        if cursor.is_some() { name.bold() } else { name },
        Span::from(part(&shown, hidden, room)).underlined(),
    ]);
    frame.render_widget(line, area);
    if cursor.is_some() {
        let column = area.x + NAME + (before.width() - hidden) as u16;
        frame.set_cursor_position(Position::new(column, area.y));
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
        } else if self.app.page().is_some() {
            self.draw_page(frame, body);
        } else {
            match (self.place, &self.look) {
                (Place::Ask, Some(_)) => self.draw_question(frame, body),
                (Place::Ask, None) => self.draw_ask(frame, body),
                (Place::LookUp, _) => self.draw_finder(frame, body),
                (Place::Accounts, _) => self.draw_accounts(frame, body),
            }
        }
        self.draw_dialog(frame);
    }

    fn top_line(&self, width: usize) -> Line<'static> {
        let place = match (&self.app.gate, self.place, &self.app.open) {
            (Gate::Open(_), Place::Ask, Some(open)) => {
                let place = open.place();
                let place = place.map(|(at, of)| format!(", {at} of {of}"));
                format!("Question {}{}", short(open.id), place.unwrap_or_default())
            }
            (Gate::Open(_), Place::Ask, None) => "Ask".into(),
            (Gate::Open(_), Place::LookUp, _) => "Look up".into(),
            (Gate::Open(_), Place::Accounts, _) => "Accounts".into(),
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
        if self.app.confirming.is_some() {
            return vec![("y", "yes"), ("n", "no")];
        }
        if let Some(typing) = &self.app.typing {
            let mut keys = vec![("Enter", "go on"), ("Esc", "stop")];
            if typing.account.accepts.len() > 1 {
                keys.insert(1, ("Ctrl-T", "other kind"));
            }
            return keys;
        }
        if self.app.agreement.is_some() {
            return vec![("o", "open the page"), ("Esc", "stop")];
        }
        match self.app.gate {
            Gate::Checking => return vec![("q", "quit")],
            Gate::SignedOut => return vec![("Enter", "sign in"), ("Esc", "quit")],
            Gate::Failed(_) => return vec![("r", "try again"), ("q", "quit")],
            Gate::Open(_) => {}
        }
        if let Some(page) = self.app.page() {
            return self.keys_of_page(page);
        }
        match (self.place, &self.look, &self.app.open) {
            (Place::Ask, Some(look), Some(open)) => self.keys_of_question(look, open),
            (Place::Ask, ..) => self.keys_of_ask(),
            (Place::LookUp, ..) => vec![
                ("Enter", "look up"),
                ("Tab", "next field"),
                ("\u{2190}\u{2192}", "choose"),
                ("Esc", "back"),
                ("PgUp PgDn", "sources"),
                ("Ctrl-U", "clear field"),
                ("Ctrl-R", "refresh sources"),
                ("Ctrl-L", "link accounts"),
                ("Ctrl-O", "accounts"),
            ],
            (Place::Accounts, ..) => vec![
                ("Enter", "link"),
                ("m", "link all missing"),
                ("t", "type"),
                ("c", "check"),
                ("u", "unlink"),
                ("Esc", "back"),
                ("C", "check all linked"),
                ("r", "refresh"),
                ("o", "sign out"),
                ("Ctrl-F", "look up"),
                ("q", "quit"),
            ],
        }
    }

    fn keys_of_ask(&self) -> Keys {
        let is_writing = !self.app.form.text.trim().is_empty();
        let rows = self.rows();
        let mut keys = Vec::new();
        if is_writing {
            keys.extend([("Enter", "ask"), ("Ctrl-J", "new line")]);
        } else if !rows.is_empty() {
            keys.extend([("Enter", "open"), ("\u{2191}\u{2193}", "choose")]);
        }
        let profiles = self.app.profiles.value.as_ref();
        if profiles.is_some_and(|profiles| profiles.len() > 1) {
            keys.push(("Tab", "other profile"));
        }
        keys.extend([("Ctrl-F", "look up"), ("Ctrl-O", "accounts")]);
        if rows
            .get(self.row())
            .is_some_and(|row| !row.state.is_final())
        {
            keys.push(("Ctrl-X", "stop"));
        }
        if is_writing {
            keys.push(("Ctrl-U", "clear"));
        }
        if !self.app.missing().is_empty() {
            keys.push(("Ctrl-L", "link accounts"));
        }
        keys.push(("Ctrl-R", "refresh"));
        keys
    }

    fn key_line(&self, width: usize) -> Line<'static> {
        let mut line = Line::default();
        let help = if self.has_help() { 8 } else { 0 };
        for (index, (key, does)) in self.keys().into_iter().enumerate() {
            if line.width() + key.width() + does.width() + 3 + help > width {
                break;
            }
            if index > 0 {
                line.push_span("  ");
            }
            line.push_span(Span::from(key).bold());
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
            let cursor = (self.focus() == Focus::Token).then_some(self.cursor);
            draw_field(frame, line, "Token", &self.token, true, cursor);
        }
    }

    fn draw_ask(&mut self, frame: &mut Frame, area: Rect) {
        let width = usize::from(area.width);
        let share = usize::from(area.height / 3).max(1);
        let has_focus = self.focus() == Focus::Question;
        let written = Written::for_field(&self.app.form.text, self.cursor, area.width);
        let field = written.rows.len().min(FIELD).min(share);
        let mut note = wrap(sending(&self.app.form), width);
        note.truncate(3);

        let mut about = Vec::new();
        let profiles = &self.app.profiles;
        if let Some(note) = profiles.note() {
            about.push(Line::from(note).yellow());
        } else if profiles.value.as_ref().is_some_and(Vec::is_empty) {
            about.push(Line::from("You may not use any profile.").yellow());
        }
        if let Some(profile) = self.app.profile() {
            about.extend(describe_profile(profile, self.app.obstacle()));
        }
        let mut about = wrap(about, width);
        about.truncate(share);

        let history = &self.app.history;
        let mut head = Vec::new();
        if let Some(note) = history.note() {
            head.push(Line::from(note).yellow());
        }
        if history.value.as_ref().is_some_and(Vec::is_empty) {
            head.push(Line::from("You have not asked anything yet."));
        }
        let head = wrap(head, width);
        let rows = self.rows();
        let [top, below, text, _, notes, names, list, more] = Layout::vertical([
            Constraint::Length(field as u16),
            Constraint::Length(note.len() as u16),
            Constraint::Length(about.len() as u16),
            Constraint::Length(1),
            Constraint::Length(head.len() as u16),
            Constraint::Length(u16::from(!rows.is_empty())),
            Constraint::Min(0),
            Constraint::Length(u16::from(self.app.next.is_some())),
        ])
        .areas(area);
        written.draw(frame, top, has_focus, "Ask anything about the business");
        frame.render_widget(Paragraph::new(note), below);
        frame.render_widget(Paragraph::new(about), text);
        frame.render_widget(Paragraph::new(head), notes);

        // The question and the result share what the other columns leave.
        let rest = width.saturating_sub(16 + 10 + 3);
        let result = rest * 35 / 100;
        let columns = |cells: [&str; 3]| {
            format!(
                "{} {} {} ",
                fit(cells[0], 16),
                fit(cells[1], 10),
                fit(cells[2], rest - result),
            )
        };
        let title = columns(["ASKED", "PROFILE", "QUESTION"]) + "RESULT";
        frame.render_widget(Line::from(title).dim(), names);
        Rows::new(rows.len(), self.row()).draw(frame, list, |index| {
            let row = &rows[index];
            let mut asked = row.heading();
            if row.conversation != row.id {
                asked.insert_str(0, "\u{21b3} ");
            }
            let cells = [&when(row.created_at), &row.profile.line(), &asked];
            Line::from(vec![
                Span::from(columns(cells.map(String::as_str))),
                Span::styled(
                    fit(&row.outcome(), result),
                    colour(row.state, row.statements),
                ),
            ])
        });
        frame.render_widget(Line::from("Go down for older questions.").dim(), more);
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
            head.push(Line::from(NO_ACCOUNTS));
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

    // --- dialogs ----------------------------------------------------------------------

    fn draw_dialog(&self, frame: &mut Frame) {
        if self.help {
            let row = |key: &str, does: &str| {
                let key = Span::from(fit(key, 14)).bold();
                Line::from(vec![key, Span::from(does.to_owned())])
            };
            let mut lines: Vec<_> = self
                .keys()
                .into_iter()
                .map(|(key, does)| row(key, does))
                .collect();
            lines.push(row("Ctrl-C", "quit, from anywhere"));
            lines.push(Line::default());
            lines.push(Line::from("Any key closes this.").dim());
            dialog(frame, "Keys", lines);
        } else if let Some(confirm) = &self.app.confirming {
            let lines = vec![
                Line::from(confirm.to_string()),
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
                let cursor = has_focus.then_some(self.cursor);
                draw_field(frame, area, name, value, *is_secret, cursor);
            }
        } else if let Some(agreement) = &self.app.agreement {
            let lines = match &agreement.prompt {
                None => vec![Line::from("Starting the sign-in\u{2026}")],
                Some(prompt) => {
                    let place = match prompt.code {
                        Some(_) => "Open this page on any device:",
                        None => "Open this page on this computer:",
                    };
                    let mut lines = vec![
                        Line::from(place),
                        Line::from(clean_line(&prompt.page)),
                        Line::default(),
                    ];
                    if let Some(code) = &prompt.code {
                        lines.push(Line::from(vec![
                            Span::from("and enter the code "),
                            Span::from(clean_line(code)).bold().reversed(),
                        ]));
                        lines.push(Line::default());
                    }
                    if let Some(page) = &prompt.direct_page {
                        lines.push(Line::from("or open:"));
                        lines.push(Line::from(clean_line(page)));
                        lines.push(Line::default());
                    }
                    lines.push(Line::from(format!("Waiting. {}", prompt.deadline())).dim());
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

fn describe_profile(profile: &ProfileSummary, obstacle: Option<String>) -> Vec<Line<'static>> {
    let mut first = Line::from(vec![
        Span::from("Profile "),
        Span::from(profile.name.line()).bold(),
    ]);
    if !profile.description.is_empty() {
        first.push_span(format!("  {}", profile.description.line()));
    }
    let mut lines = vec![first];
    lines.extend(obstacle.map(|text| Line::from(text).yellow()));
    let missing = profile.missing();
    lines.extend(missing.map(|text| Line::from(text + " Ctrl-L links them.").yellow()));
    lines.push(Line::from(profile.about()).dim());
    lines
}
