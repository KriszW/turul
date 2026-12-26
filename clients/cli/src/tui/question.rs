//! One question with its answer: the parts of it, and the keys that move in them.

use ratatui::Frame;
use ratatui::crossterm::event::{KeyCode, KeyEvent};
use ratatui::layout::{Constraint, Layout, Rect};
use ratatui::style::Stylize;
use ratatui::text::{Line, Span};
use ratatui::widgets::Paragraph;
use turul_sdk::app::{Confirm, Load, Open, Section};
use turul_sdk::describe::{ESTIMATES, NO_USAGE, when};
use turul_sdk::models::{Answer, SentReport, ShownReport, UsageReport};
use uuid::Uuid;

use super::draw::{Keys, Rows, scrolled, sending};
use super::text::{Written, fit, styled, wrap};
use super::{Focus, Ui, View, motion, moved};
use crate::ask;

/// The most rows that the field below an answer gets.
const REPLY: usize = 4;

/// Where the person is in the open question.
pub struct Look {
    pub id: Uuid,
    pub section: Section,
    /// The selected source of the answer, and how far the text is scrolled.
    view: View,
    /// The field for the next question has the focus.
    pub is_replying: bool,
}

impl Look {
    pub fn new(id: Uuid) -> Self {
        Self {
            id,
            section: Section::Answer,
            view: View::default(),
            is_replying: false,
        }
    }

    fn turn_to(&mut self, section: Section) {
        self.section = section;
        self.view = View::default();
    }
}

impl Ui {
    pub fn keys_of_question(&self, look: &Look, open: &Open) -> Keys {
        if look.is_replying {
            return vec![
                ("Enter", "ask"),
                ("PgUp PgDn", "scroll"),
                ("Ctrl-J", "new line"),
                ("Ctrl-U", "clear"),
                ("Esc", "leave the field"),
            ];
        }
        let mut keys = Vec::new();
        let answer = open.answer().filter(|_| look.section == Section::Answer);
        if answer.is_some_and(|answer| !answer.citations.is_empty()) {
            keys.extend([("\u{2191}\u{2193}", "choose"), ("Enter", "open source")]);
        }
        if look.section == Section::Sent {
            keys.push(("n p", "request"));
        }
        if open.can_follow() {
            keys.push(("f", "ask further"));
        }
        if open.is_running() {
            keys.push(("x", "stop"));
        }
        keys.extend([("Tab 1-4", "part"), ("Esc", "back")]);
        if open.place().is_some() {
            keys.push(("\u{2190}\u{2192}", "conversation"));
        }
        if answer.is_some() {
            keys.push(("t", "names or tokens"));
        }
        if open.can_follow() {
            keys.push(("e", "change and ask again"));
        }
        keys.extend([
            ("PgUp PgDn", "scroll"),
            ("r", "refresh"),
            ("Ctrl-F", "look up"),
            ("Ctrl-O", "accounts"),
        ]);
        keys
    }

    pub fn key_in_question(&mut self, key: &KeyEvent) {
        let (Some(open), Some(look)) = (&mut self.app.open, &mut self.look) else {
            return;
        };
        if look.is_replying {
            return self.key_in_reply(key);
        }
        let parts = Section::ALL.len();
        let at = Section::ALL.iter().position(|s| *s == look.section);
        let at = at.unwrap_or(0);
        match key.code {
            KeyCode::Esc | KeyCode::Char('q') => {
                self.app.close_question();
                self.cursor = usize::MAX;
            }
            KeyCode::Tab => look.turn_to(Section::ALL[(at + 1) % parts]),
            KeyCode::BackTab => look.turn_to(Section::ALL[(at + parts - 1) % parts]),
            KeyCode::Char(c @ '1'..='4') => {
                look.turn_to(Section::ALL[c as usize - '1' as usize]);
            }
            KeyCode::Left => self.turn_question(-1),
            KeyCode::Right => self.turn_question(1),
            KeyCode::Char('r') => self.app.refresh_with(look.section),
            KeyCode::Char('x') if open.is_running() => {
                let id = open.id;
                self.app.ask_first(Confirm::Cancel(id));
            }
            KeyCode::Char('f') if open.can_follow() => {
                look.turn_to(Section::Answer);
                look.is_replying = true;
                self.cursor = usize::MAX;
            }
            KeyCode::Char('e') if open.can_follow() => self.change_question(),
            KeyCode::Char('t') if look.section == Section::Answer => open.tokens ^= true,
            KeyCode::Char(c @ ('n' | 'p')) if look.section == Section::Sent => {
                if self.app.turn_step(if c == 'n' { 1 } else { -1 }) {
                    look.view = View::default();
                }
            }
            _ => self.key_in_part(key),
        }
    }

    /// Chooses a source, or moves in the text of the part.
    fn key_in_part(&mut self, key: &KeyEvent) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let answer = open.answer().filter(|_| look.section == Section::Answer);
        let sources = answer.map_or(0, |answer| answer.citations.len());
        let by = match key.code {
            KeyCode::Up | KeyCode::Char('k') if sources > 0 => -1,
            KeyCode::Down | KeyCode::Char('j') if sources > 0 => 1,
            KeyCode::Enter if sources > 0 => {
                let selected = look.view.selected.min(sources - 1);
                return self.app.open_citation(selected);
            }
            _ => {
                if let Some(by) = motion(key, self.page) {
                    look.view.scroll = look.view.scroll.saturating_add_signed(by);
                }
                return;
            }
        };
        look.view.selected = moved(look.view.selected, by, sources);
    }

    fn key_in_reply(&mut self, key: &KeyEvent) {
        let Some(look) = &mut self.look else { return };
        match key.code {
            KeyCode::Esc => look.is_replying = false,
            KeyCode::Enter => self.app.submit_reply(),
            KeyCode::Up | KeyCode::Down | KeyCode::PageUp | KeyCode::PageDown => {
                if let Some(by) = motion(key, self.page) {
                    look.view.scroll = look.view.scroll.saturating_add_signed(by);
                }
            }
            _ => {
                self.edit(key);
            }
        }
    }

    /// Shows another question of the conversation, and the same part of it.
    fn turn_question(&mut self, by: isize) {
        let section = self.look.as_ref().map(|look| look.section);
        if self.app.turn(by)
            && let (Some(open), Some(section)) = (&self.app.open, section)
        {
            self.look = Some(Look {
                section,
                ..Look::new(open.id)
            });
        }
    }

    /// Goes to the field with the question that is open.
    fn change_question(&mut self) {
        let before = self.look.as_ref().map(|look| look.id);
        self.app.ask_again();
        self.cursor = usize::MAX;
        let now = self.app.open.as_ref().map(|open| open.id);
        if now != before {
            self.look = now.map(|id| Look {
                is_replying: true,
                ..Look::new(id)
            });
        }
    }

    // --- drawing ----------------------------------------------------------------------

    pub fn draw_question(&mut self, frame: &mut Frame, area: Rect) {
        let has_focus = self.focus() == Focus::Reply;
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let width = usize::from(area.width);
        let Some(question) = &open.question.value else {
            let note = open.question.note().unwrap_or_default();
            let note = wrap(vec![Line::from(note)], width);
            frame.render_widget(Paragraph::new(note), area);
            return;
        };
        let asked = question.asked();
        let asked = asked.lines().map(|line| Line::from(line.to_owned()).bold());
        let mut head = wrap(asked.collect(), width);
        head.truncate(3);
        head.extend(wrap(vec![Line::from(question.about())], width));
        if open.question.error.is_some() {
            let note = open.question.note().unwrap_or_default();
            head.extend(wrap(vec![Line::from(note).yellow()], width));
        }
        let [top, tabs, _, body] = Layout::vertical([
            Constraint::Length(head.len() as u16),
            Constraint::Length(1),
            Constraint::Length(1),
            Constraint::Min(0),
        ])
        .areas(area);
        frame.render_widget(Paragraph::new(head), top);
        frame.render_widget(Line::from(tab_names(look.section)), tabs);

        let lines = match (look.section, question.no_answer(), &question.answer) {
            (Section::Usage, ..) => told(&open.usage, usage),
            (_, Some(reason), _) => {
                let steps = question.looked_up.iter().filter(|_| open.is_running());
                let steps = steps.map(|step| Line::from(step.about()).dim());
                [Line::from(reason)].into_iter().chain(steps).collect()
            }
            (Section::Answer, _, Some(answer)) => said(open, answer),
            (Section::Shown, ..) => told(&open.shown, shown),
            (Section::Sent, ..) => told(&open.sent, sent),
            _ => Vec::new(),
        };
        if look.section != Section::Answer {
            self.page = usize::from(body.height).max(1);
            scrolled(frame, body, lines, &mut look.view);
            return;
        }

        let reply = self.app.reply();
        let written = reply.map(|form| Written::for_field(&form.text, self.cursor, body.width));
        let field = written
            .as_ref()
            .map_or(0, |field| field.rows.len().min(REPLY));
        let mut note = reply.map_or_else(Vec::new, sending);
        note = wrap(note, width);
        note.truncate(3);
        let citations = question.answer.as_ref();
        let citations = citations.map_or(&[][..], |answer| &answer.citations);
        let taken = field + note.len() + 3;
        let share = (usize::from(body.height).saturating_sub(taken) / 3).max(1);
        let rows = citations.len().min(share);
        let [text, _, title, list, _, field, below] = Layout::vertical([
            Constraint::Min(0),
            Constraint::Length(u16::from(rows > 0)),
            Constraint::Length(u16::from(rows > 0)),
            Constraint::Length(rows as u16),
            Constraint::Length(u16::from(field > 0)),
            Constraint::Length(field as u16),
            Constraint::Length(note.len() as u16),
        ])
        .areas(body);
        self.page = usize::from(text.height).max(1);
        scrolled(frame, text, lines, &mut look.view);
        frame.render_widget(Line::from("Sources").bold(), title);
        look.view.selected = look.view.selected.min(citations.len().saturating_sub(1));
        Rows::new(citations.len(), look.view.selected).draw(frame, list, |index| {
            let citation = &citations[index];
            let about = open.read(&citation.about());
            Line::from(fit(&format!("{:<3} {about}", citation.id.line()), width))
        });
        if let Some(written) = written {
            let empty = match has_focus {
                true => "What else do you want to know?",
                false => "Press f to ask further.",
            };
            written.draw(frame, field, has_focus, empty);
        }
        frame.render_widget(Paragraph::new(note), below);
    }
}

fn tab_names(selected: Section) -> Vec<Span<'static>> {
    let mut tabs = Vec::new();
    for (index, section) in Section::ALL.into_iter().enumerate() {
        let name = Span::from(format!("{} {}", index + 1, section.title()));
        let is_selected = section == selected;
        tabs.push(if is_selected { name.reversed() } else { name });
        tabs.push(Span::from("  "));
    }
    tabs
}

/// What the server said about a part, and why it is not all.
fn told<T>(load: &Load<T>, describe: impl FnOnce(&T) -> Vec<Line<'static>>) -> Vec<Line<'static>> {
    let note = load.note().map(|note| Line::from(note).yellow());
    let mut lines: Vec<_> = note.into_iter().collect();
    if let Some(value) = &load.value {
        lines.extend(describe(value));
    }
    lines
}

fn said(open: &Open, answer: &Answer) -> Vec<Line<'static>> {
    let mut lines = Vec::new();
    if let Some(note) = open.names_note() {
        lines.extend([Line::from(note).yellow(), Line::default()]);
    } else if open.tokens {
        let note = "This is what the model wrote. It never sees the names. Press t for them.";
        lines.extend([Line::from(note).dim(), Line::default()]);
    }
    let text = ask::said(answer) + &ask::limits(answer);
    lines.extend(styled(&open.read(&text)));
    lines
}

fn shown(report: &ShownReport) -> Vec<Line<'static>> {
    let mut lines = styled(ask::list_of(&report.shown).trim_start());
    let until = when(report.expires_at);
    lines.push(Line::default());
    lines.push(Line::from(format!("The server keeps this until {until}.")).dim());
    lines
}

fn sent(report: &SentReport) -> Vec<Line<'static>> {
    let about = format!(
        "This is request {} of {} as it was sent. The server keeps it until {}.",
        report.step,
        report.steps,
        when(report.expires_at)
    );
    let mut lines = vec![Line::from(about).dim(), Line::default()];
    let text = report.text.lines().map(|line| line.replace('\t', "    "));
    lines.extend(text.map(Line::from));
    lines
}

fn usage(report: &UsageReport) -> Vec<Line<'static>> {
    if report.totals.is_empty() {
        return vec![Line::from(NO_USAGE)];
    }
    let mut lines = Vec::new();
    for total in &report.totals {
        lines.push(Line::from(total.name()).bold());
        lines.push(Line::from(format!("  {}", total.tokens())));
        lines.push(Line::from(format!("  estimate: {}", total.cost())));
    }
    lines.extend(report.unreported().map(|text| Line::from(text).yellow()));
    lines.push(Line::default());
    lines.extend(report.calls.iter().map(|call| Line::from(call.about())));
    lines.push(Line::default());
    lines.push(Line::from(ESTIMATES).dim());
    lines
}
