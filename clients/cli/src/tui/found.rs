//! Looking things up: what to look for, and the things that were found.

use ratatui::Frame;
use ratatui::crossterm::event::{KeyCode, KeyEvent};
use ratatui::layout::{Constraint, Layout, Rect};
use ratatui::style::Stylize;
use ratatui::text::{Line, Span};
use ratatui::widgets::Paragraph;
use turul_sdk::Text;
use turul_sdk::app::{Page, about};
use turul_sdk::describe::{GAPS, MORE, NOTHING};
use turul_sdk::text::clean_line;

use super::draw::{Keys, NAME, Rows, draw_field, scrolled};
use super::text::{fit, styled, wrap};
use super::{Focus, Place, Ui, View, motion, moved};
use crate::look;
use crate::output::section;

/// The rows of the finder before its fields: the tool and the profile.
pub const FIRST_FIELD: usize = 2;

const FIRST_TIME: &str = "Reading the sources. The first time, that can take minutes.";

impl Ui {
    // --- the finder -------------------------------------------------------------------

    pub fn key_in_finder(&mut self, key: &KeyEvent) {
        let spots = FIRST_FIELD + self.app.finder.fields().len();
        self.spot = self.spot.min(spots - 1);
        let by = match key.code {
            KeyCode::Left | KeyCode::BackTab | KeyCode::Up => -1,
            _ => 1,
        };
        match key.code {
            KeyCode::Esc => self.go(Place::Ask),
            KeyCode::Enter => self.app.look_up(),
            KeyCode::Tab | KeyCode::Down | KeyCode::BackTab | KeyCode::Up => {
                let next = self.spot.cast_signed() + by;
                self.spot = next.rem_euclid(spots.cast_signed()).cast_unsigned();
                self.cursor = usize::MAX;
            }
            KeyCode::PageUp => self.sources = self.sources.saturating_sub(self.page),
            KeyCode::PageDown => self.sources += self.page,
            KeyCode::Char('r') if super::is_ctrl(key) => self.app.refresh_sources(),
            KeyCode::Char('l') if super::is_ctrl(key) => self.link_missing(),
            KeyCode::Left | KeyCode::Right | KeyCode::Char(' ') if self.spot == 0 => {
                self.app.finder.turn(by);
            }
            KeyCode::Left | KeyCode::Right | KeyCode::Char(' ') if self.spot == 1 => {
                self.next_profile(by);
            }
            _ => {
                self.edit(key);
            }
        }
    }

    pub fn draw_finder(&mut self, frame: &mut Frame, area: Rect) {
        let width = usize::from(area.width);
        let (finder, focus) = (&self.app.finder, self.focus());
        let fields = finder.fields();
        self.spot = self.spot.min(FIRST_FIELD + fields.len() - 1);

        let mut note = Vec::new();
        if let Some(error) = &finder.error {
            note.push(Line::from(error.sentence()).red());
        }
        let mut note = wrap(note, width);
        note.truncate(3);
        let [rows, below, _, title, list] = Layout::vertical([
            Constraint::Length((FIRST_FIELD + fields.len()) as u16),
            Constraint::Length(note.len() as u16),
            Constraint::Length(1),
            Constraint::Length(1),
            Constraint::Min(0),
        ])
        .areas(area);
        frame.render_widget(Paragraph::new(note), below);

        let choices = [
            ("Look up", finder.tool.to_string(), about(finder.tool)),
            ("Profile", clean_line(&self.app.form.profile), ""),
        ];
        for (index, (place, (name, value, about))) in rows.rows().zip(choices).enumerate() {
            let has_focus = self.spot == index && self.app.typing.is_none();
            let name = Span::from(fit(name, NAME.into()));
            let value = Span::from(format!("\u{2190} {value} \u{2192}"));
            let line = Line::from(vec![
                if has_focus { name.bold() } else { name },
                if has_focus { value.reversed() } else { value },
                Span::from(format!("  {about}")).dim(),
            ]);
            frame.render_widget(line, place);
        }
        for (place, field) in rows.rows().skip(FIRST_FIELD).zip(fields) {
            let has_focus = focus == Focus::Finder(*field);
            let (name, value) = (field.label(finder.tool), finder.value(*field));
            draw_field(
                frame,
                place,
                name,
                value,
                false,
                has_focus.then_some(self.cursor),
            );
            if value.is_empty() && place.width > NAME {
                let place = Rect::new(place.x + NAME, place.y, place.width - NAME, 1);
                let example = fit(field.example(finder.tool), place.width.into());
                frame.render_widget(Line::from(example).dim(), place);
            }
        }

        let sources = &self.app.sources;
        let mut lines = Vec::new();
        if sources.loading && sources.value.is_none() {
            lines.push(Line::from(FIRST_TIME).yellow());
        } else if let Some(note) = sources.note().filter(|_| !self.app.form.profile.is_empty()) {
            lines.push(Line::from(note).yellow());
        }
        if let Some(sources) = &sources.value {
            lines.extend(sources.plain().lines().map(|line| {
                let line = line.replace('\t', "    ");
                match line.strip_prefix("## ") {
                    Some(name) => Line::from(name.to_owned()).bold(),
                    None => Line::from(line),
                }
            }));
        }
        frame.render_widget(
            Line::from("What this profile can look things up in").bold(),
            title,
        );
        let mut view = View {
            scroll: self.sources,
            ..View::default()
        };
        scrolled(frame, list, lines, &mut view);
        self.sources = view.scroll;
        self.page = usize::from(list.height).max(1);
    }

    // --- pages ------------------------------------------------------------------------

    pub fn keys_of_page(&self, page: &Page) -> Keys {
        let selected = self.views.last().map_or(0, |view| view.selected);
        let mut keys = Vec::new();
        if page.items().len() > 1 {
            keys.push(("\u{2191}\u{2193}", "choose"));
        }
        if page.opens(selected).is_some() {
            keys.push(("Enter", "open"));
        }
        if page.further().is_some() {
            keys.push(("m", "lines after these"));
        }
        if page.whole().is_some() {
            keys.push(("w", "whole file"));
        }
        keys.extend([("PgUp PgDn", "scroll"), ("r", "refresh"), ("Esc", "back")]);
        if page
            .items()
            .get(selected)
            .is_some_and(|item| !item.columns.is_empty())
        {
            keys.push(("\u{2190}\u{2192}", "sideways"));
        }
        keys.extend([("Ctrl-F", "look up"), ("Ctrl-O", "accounts")]);
        keys
    }

    pub fn key_on_page(&mut self, key: &KeyEvent) {
        let (Some(page), Some(view)) = (self.app.page(), self.views.last_mut()) else {
            return;
        };
        let items = page.items().len();
        match key.code {
            KeyCode::Esc | KeyCode::Char('q') | KeyCode::Backspace => {
                self.app.back();
                self.cursor = usize::MAX;
            }
            KeyCode::Up | KeyCode::Down | KeyCode::Char('k' | 'j') if items > 1 => {
                let by = motion(key, self.page).unwrap_or_default();
                *view = View {
                    selected: moved(view.selected, by, items),
                    ..View::default()
                };
            }
            KeyCode::Left => view.sideways = view.sideways.saturating_sub(8),
            KeyCode::Right => view.sideways += 8,
            KeyCode::Enter => {
                let selected = view.selected;
                self.app.open_item(selected);
            }
            KeyCode::Char('m') => {
                if let Some(further) = page.further() {
                    self.app.open_part(further);
                }
            }
            KeyCode::Char('w') => {
                if let Some(whole) = page.whole() {
                    self.app.open_part(whole);
                }
            }
            KeyCode::Char('r') => self.app.refresh_page(),
            _ => {
                if let Some(by) = motion(key, self.page) {
                    view.scroll = view.scroll.saturating_add_signed(by);
                }
            }
        }
    }

    pub fn draw_page(&mut self, frame: &mut Frame, area: Rect) {
        let (Some(page), Some(view)) = (self.app.page(), self.views.last_mut()) else {
            return;
        };
        let width = usize::from(area.width);
        let items = page.items();
        let found = page.found.value.as_ref();
        let gaps: Vec<_> = found
            .map_or(&[][..], |found| &found.gaps)
            .iter()
            .map(Text::line)
            .collect();

        let mut head = Vec::new();
        if found.is_none() && page.found.loading {
            head.push(Line::from(FIRST_TIME).yellow());
        } else if let Some(note) = page.found.note() {
            head.push(Line::from(note).yellow());
        }
        if found.is_some() && items.is_empty() {
            head.push(Line::from(NOTHING));
        }
        if !items.is_empty() && !gaps.is_empty() {
            let gaps = format!("Gaps: {}", gaps.join("; "));
            head.push(Line::from(gaps).yellow());
        }
        if found.is_some_and(|found| found.cut) {
            head.push(Line::from(MORE).dim());
        }
        let mut head = wrap(head, width);
        head.truncate(4);
        let share = (usize::from(area.height).saturating_sub(head.len() + 2) / 3).max(1);
        let rows = if items.len() > 1 {
            items.len().min(share)
        } else {
            0
        };
        let [title, top, list, _, body] = Layout::vertical([
            Constraint::Length(1),
            Constraint::Length(head.len() as u16),
            Constraint::Length(rows as u16),
            Constraint::Length(1),
            Constraint::Min(0),
        ])
        .areas(area);
        frame.render_widget(Line::from(fit(&page.title, width)).bold(), title);
        frame.render_widget(Paragraph::new(head), top);
        view.selected = view.selected.min(items.len().saturating_sub(1));
        Rows::new(items.len(), view.selected).draw(frame, list, |index| {
            let item = &items[index];
            let facts = item.facts();
            let first = facts.first().map_or("", String::as_str);
            Line::from(fit(&format!("{}  {first}", item.heading()), width))
        });
        self.page = usize::from(body.height).max(1);

        let Some(item) = items.get(view.selected) else {
            let gaps = section(GAPS, &gaps);
            return scrolled(frame, body, styled(gaps.trim_start()), view);
        };
        let lines = styled(&(look::one(item) + &section(GAPS, &gaps)));
        if item.columns.is_empty() {
            view.sideways = 0;
            scrolled(frame, body, lines, view);
        } else {
            draw_table(frame, body, lines, view);
        }
    }
}

/// Rows of a table stay on one line each, so it can be moved sideways.
fn draw_table(frame: &mut Frame, area: Rect, lines: Vec<Line<'static>>, view: &mut View) {
    let widest = lines.iter().map(Line::width).max().unwrap_or(0);
    let last = |size: usize, room: u16| size.saturating_sub(room.into());
    view.sideways = view.sideways.min(last(widest, area.width));
    view.scroll = view.scroll.min(last(lines.len(), area.height));
    let shown: Vec<_> = lines
        .into_iter()
        .skip(view.scroll)
        .take(area.height.into())
        .collect();
    let sideways = u16::try_from(view.sideways).unwrap_or(u16::MAX);
    frame.render_widget(Paragraph::new(shown).scroll((0, sideways)), area);
}
