//! The field that questions are written in, with everything that goes along with them.

use eframe::egui;
use egui::text::{CCursor, CCursorRange};
use egui::{
    Event, EventFilter, Frame, Id, Key, KeyboardShortcut, Margin, Modifiers, Popup,
    PopupCloseBehavior, Rect, RectAlign, Response, ScrollArea, Sense, Stroke, TextEdit, Ui, Vec2,
    WidgetInfo, WidgetType, pos2, vec2,
};
use turul_sdk::app::{App, Field, Finder, Form, TOOLS, about};
use turul_sdk::describe::wanted;
use turul_sdk::models::{ProfileSummary, Tool};
use turul_sdk::text::clean_line;
use uuid::Uuid;

use crate::kit::{
    self, Kind, Press, block, callout, cut, from_right, link, one_line, paint_icon, ring, spinner,
};
use crate::panel::title;
use crate::theme::{LINE, Tone, medium, palette};
use crate::turn::heading;
use crate::{Act, Place, icons};

const PRIVATE: &str = "Personal data is replaced with tokens before a model sees it.";

/// What the field remembers besides its text, which the application keeps.
#[derive(Default)]
pub struct Composer {
    /// The field gets the focus as soon as it is there.
    pub wants_focus: bool,
    /// Which command is chosen in the list of commands.
    at: usize,
    /// The text for which the list of commands has been closed.
    closed: Option<String>,
}

/// Each question has a field of its own, so that undo never brings back another text.
pub fn field_of(app: &App) -> Id {
    let from = app.open.as_ref().map_or(Uuid::nil(), |open| open.id);
    Id::new(("composer", from))
}

// --- commands --------------------------------------------------------------------------

/// A question that starts with `/` and the name of a tool looks something up instead.
pub fn command(text: &str) -> Option<(Tool, &str)> {
    let text = text.trim().strip_prefix('/')?;
    let (name, rest) = text.split_once(char::is_whitespace).unwrap_or((text, ""));
    let tool = TOOLS.into_iter().find(|tool| tool.as_str() == name)?;
    Some((tool, rest.trim()))
}

/// Fills in what a command says. Rows need a table, and conditions can follow it.
pub fn fill(finder: &mut Finder, tool: Tool, text: &str) {
    *finder = Finder::default();
    finder.tool = tool;
    if tool != Tool::Rows {
        text.clone_into(finder.value_mut(Field::Text));
        return;
    }
    let (table, rest) = text.split_once(char::is_whitespace).unwrap_or((text, ""));
    table.clone_into(finder.value_mut(Field::Table));
    let has_conditions = rest.contains(['=', '~', '<', '>']);
    let field = if has_conditions {
        Field::Filters
    } else {
        Field::Text
    };
    rest.trim().clone_into(finder.value_mut(field));
}

/// The commands that a text can become, while only its first word is being written.
fn commands(text: &str) -> Vec<Tool> {
    let name = text.strip_prefix('/');
    let Some(name) = name.filter(|name| !name.contains(char::is_whitespace)) else {
        return Vec::new();
    };
    let tools = TOOLS.into_iter();
    tools
        .filter(|tool| tool.as_str().starts_with(name))
        .collect()
}

impl Composer {
    fn suggestions(&self, text: &str) -> Vec<Tool> {
        if self.closed.as_deref() == Some(text) {
            return Vec::new();
        }
        commands(text)
    }

    /// Closes the list of commands. Returns false when it is not open.
    pub fn close_commands(&mut self, app: &App) -> bool {
        let text = app.draft().map_or("", |form| form.text.as_str());
        let is_open = !self.suggestions(text).is_empty();
        if is_open {
            self.closed = Some(text.to_owned());
        }
        is_open
    }

    /// Moves in the list of commands. Returns the command that was taken.
    fn choose(&mut self, ui: &Ui, found: &[Tool]) -> Option<Tool> {
        let taken = |key| ui.input_mut(|input| input.consume_key(Modifiers::NONE, key));
        let last = found.len().checked_sub(1)?;
        self.at = self.at.min(last);
        if taken(Key::ArrowDown) {
            self.at = if self.at == last { 0 } else { self.at + 1 };
        }
        if taken(Key::ArrowUp) {
            self.at = self.at.checked_sub(1).unwrap_or(last);
        }
        (taken(Key::Tab) || taken(Key::Enter)).then(|| found[self.at])
    }
}

// --- the composer ----------------------------------------------------------------------

impl Composer {
    /// Shows the field with its controls. Below it stands what a person has to know before
    /// asking.
    pub fn show(&mut self, ui: &mut Ui, app: &mut App, acts: &mut Vec<Act>) {
        let id = field_of(app);
        let has_focus = ui.memory(|memory| memory.has_focus(id));
        let palette = palette(ui);
        let line = if has_focus {
            palette.weak
        } else {
            palette.line
        };
        let frame = Frame::new()
            .fill(palette.raised)
            .stroke(Stroke::new(1.0, line))
            .corner_radius(18)
            .shadow(egui::Shadow {
                offset: [0, 2],
                blur: 12,
                spread: 0,
                color: egui::Color32::from_black_alpha(14),
            })
            .inner_margin(Margin {
                left: 10,
                right: 10,
                top: 10,
                bottom: 8,
            });
        let shown = frame.show(ui, |ui| {
            ui.set_width(ui.available_width());
            brought(ui, app, acts);
            let text = self.field(ui, app, id, acts);
            ui.add_space(4.0);
            block(ui, "controls", |ui| controls(ui, app, acts));
            text
        });
        let card = shown.response;
        self.list_commands(ui, app, id, &card);
        ui.add_space(2.0);
        block(ui, "note", |ui| note(ui, app));
    }

    fn field(&mut self, ui: &mut Ui, app: &mut App, id: Id, acts: &mut Vec<Act>) -> Response {
        let last = last_question(app);
        let is_new = app.open.is_none();
        let is_withheld = app
            .open
            .as_ref()
            .and_then(|open| open.question.value.as_ref())
            .is_some_and(|question| question.withheld);
        let most = (ui.ctx().content_rect().height() * 0.38).clamp(LINE, 320.0);
        let has_focus = ui.memory(|memory| memory.has_focus(id));
        let mut nothing = Form::default();
        let form = app.draft_mut();
        let is_there = form.is_some();
        let form = form.unwrap_or(&mut nothing);

        let mut is_sent = false;
        let found = self.suggestions(&form.text);
        if has_focus && !form.sending {
            if let Some(tool) = self.choose(ui, &found) {
                self.take(ui, form, id, tool);
            } else if form.text.is_empty()
                && let Some(last) = last
                && ui.input_mut(|input| input.consume_key(Modifiers::NONE, Key::ArrowUp))
            {
                acts.push(Act::Change(last));
            }
            is_sent = enter(ui);
        }
        let hint = match (is_there, is_withheld, is_new) {
            (false, true, _) => "Nothing can go on from a question that is withheld",
            (false, ..) => "Loading\u{2026}",
            (_, _, true) => "Ask anything about the business",
            _ => "Ask a follow-up",
        };
        let area = ScrollArea::vertical()
            .id_salt(id)
            .max_height(most)
            .auto_shrink([false, true]);
        let shown = area.show(ui, |ui| {
            let field = TextEdit::multiline(&mut form.text)
                .id(id)
                .frame(Frame::new().inner_margin(Margin::symmetric(6, 4)))
                .hint_text(hint)
                .desired_rows(if is_new { 2 } else { 1 })
                .desired_width(f32::INFINITY)
                .interactive(is_there && !form.sending)
                .return_key(KeyboardShortcut::new(Modifiers::SHIFT, Key::Enter));
            ui.add(field)
        });
        let field = shown.inner;
        if !found.is_empty() {
            // Otherwise the tabulator would leave the field.
            let filter = EventFilter {
                tab: true,
                horizontal_arrows: true,
                vertical_arrows: true,
                escape: false,
            };
            ui.memory_mut(|memory| memory.set_focus_lock_filter(id, filter));
        }
        kit::name(ui, &field, "Question");
        if field.changed() {
            form.error = None;
            self.at = 0;
            self.closed = None;
        }
        if is_there && !form.sending && std::mem::take(&mut self.wants_focus) {
            field.request_focus();
        }
        // Sending may fail, and then the field is needed again.
        let was_sending = ui.data_mut(|data| {
            let last = data.get_temp_mut_or_default::<bool>(id);
            std::mem::replace(last, form.sending)
        });
        let is_free = ui.memory(|memory| memory.focused().is_none());
        if was_sending && !form.sending && form.error.is_some() && is_free {
            field.request_focus();
        }
        if is_sent && !form.sending {
            acts.push(Act::Submit);
        }
        field
    }

    /// Writes a command into the field, so that only what it is about is missing.
    fn take(&mut self, ui: &Ui, form: &mut Form, id: Id, tool: Tool) {
        form.text = format!("/{tool} ");
        form.error = None;
        self.at = 0;
        put_cursor_at_end(ui, id, &form.text);
    }

    fn list_commands(&mut self, ui: &Ui, app: &mut App, id: Id, card: &Response) {
        let has_focus = ui.memory(|memory| memory.has_focus(id));
        let text = app.draft().map_or("", |form| form.text.as_str());
        let found = self.suggestions(text);
        // It stays on the side with more room, however short it gets.
        let is_low = card.rect.center().y > ui.ctx().content_rect().center().y;
        let (side, other) = if is_low {
            (RectAlign::TOP_START, RectAlign::BOTTOM_START)
        } else {
            (RectAlign::BOTTOM_START, RectAlign::TOP_START)
        };
        let others = [other];
        // A click on the list takes the focus from the field.
        let popup = Popup::from_response(card)
            .id(Id::new("commands"))
            .align(side)
            .align_alternatives(&others)
            .width(card.rect.width().min(520.0))
            .gap(8.0)
            .close_behavior(PopupCloseBehavior::IgnoreClicks)
            .open(!found.is_empty() && (has_focus || ui.input(|input| input.pointer.any_down())));
        let mut taken = None;
        popup.show(|ui| {
            kit::list_caption(ui, "Look something up without a model");
            for (index, tool) in found.iter().enumerate() {
                let name = format!("/{tool}");
                let row = Press::new(&name)
                    .with(icons::tool(*tool))
                    .trail(about(*tool))
                    .chosen(index == self.at)
                    .wide();
                if row.clicked(ui) {
                    taken = Some(*tool);
                }
            }
        });
        if let (Some(tool), Some(form)) = (taken, app.draft_mut()) {
            self.take(ui, form, id, tool);
            ui.memory_mut(|memory| memory.request_focus(id));
        }
    }
}

/// Writing goes on after what has been filled in.
pub fn put_cursor_at_end(ui: &Ui, id: Id, text: &str) {
    let mut state = TextEdit::load_state(ui.ctx(), id).unwrap_or_default();
    let end = CCursor::new(text.chars().count());
    let end = CCursorRange::one(end);
    state.cursor.set_char_range(Some(end));
    TextEdit::store_state(ui.ctx(), id, state);
}

/// Takes Enter, unless it is meant for a new line. A key that is held down sends once.
fn enter(ui: &Ui) -> bool {
    let mut is_pressed = false;
    ui.input_mut(|input| {
        input.events.retain(|event| match event {
            Event::Key {
                key: Key::Enter,
                pressed: true,
                repeat,
                modifiers,
                ..
            } if !modifiers.shift => {
                is_pressed |= !repeat;
                false
            }
            _ => true,
        });
    });
    is_pressed
}

/// The last question of the open conversation.
pub fn last_question(app: &App) -> Option<Uuid> {
    let open = app.open.as_ref()?;
    let thread = open.thread.value.as_ref();
    let last = thread.and_then(|thread| thread.last());
    Some(last.map_or(open.id, |row| row.id))
}

/// What goes along with the question: another place to go on from, and things that are
/// looked at first.
fn brought(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    let open = app.open.as_ref().map(|open| open.id);
    let last = last_question(app);
    let from = open.filter(|id| last != Some(*id));
    let lookups = app.draft().map_or(&[][..], |form| form.lookups.as_slice());
    if from.is_none() && lookups.is_empty() {
        return;
    }
    ui.horizontal_wrapped(|ui| {
        ui.spacing_mut().item_spacing = vec2(6.0, 6.0);
        if let (Some(from), Some(last)) = (from, last) {
            let text = format!("Goes on from: {}", heading(app, from));
            let tip = "Go on from the last question instead";
            if taken_away(ui, icons::REPLY, &text, tip) {
                acts.push(Act::ReplyFrom(last));
            }
        }
        for (index, lookup) in lookups.iter().enumerate() {
            let text = wanted(lookup);
            let tip = format!("Take away {text}");
            if taken_away(ui, icons::tool(lookup.tool), &text, &tip) {
                acts.push(Act::Detach(index));
            }
        }
    });
    ui.add_space(2.0);
}

/// Something that goes along, with a sign that takes it away. Returns whether it was used.
fn taken_away(ui: &mut Ui, sign: char, text: &str, tip: &str) -> bool {
    let palette = palette(ui);
    let most = (ui.max_rect().width() - 70.0).clamp(40.0, 340.0);
    let font = egui::FontId::new(12.5, medium());
    let words = one_line(ui, text, font, palette.text, most);
    let size = vec2(words.size().x + 58.0, 28.0);
    let (rect, whole) = ui.allocate_exact_size(size, Sense::hover());
    whole.widget_info(|| WidgetInfo::labeled(WidgetType::Label, true, text));
    ui.painter().rect_filled(rect, 8, palette.hover);
    let middle = rect.center().y;
    paint_icon(
        ui,
        pos2(rect.left() + 15.0, middle),
        sign,
        14.0,
        palette.accent,
    );
    let at = pos2(rect.left() + 28.0, middle - words.size().y / 2.0);
    ui.painter().galley(at, words, palette.text);
    let place = Rect::from_center_size(pos2(rect.right() - 14.0, middle), Vec2::splat(20.0));
    let cross = ui.interact(place, whole.id.with("away"), Sense::click());
    cross.widget_info(|| WidgetInfo::labeled(WidgetType::Button, true, tip));
    let cross = link(cross);
    let colour = if cross.hovered() {
        palette.text
    } else {
        palette.weak
    };
    paint_icon(ui, place.center(), icons::CLOSE, 13.0, colour);
    ring(ui, &cross, 6);
    cross.on_hover_text(tip).clicked()
}

fn controls(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    let draft = app.draft();
    let is_sending = draft.is_some_and(|form| form.sending);
    let running = app.open.as_ref().filter(|open| open.is_running());
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 4.0;
        let add = Press::icon(icons::PLUS, "Bring something along").show(ui);
        Popup::menu(&add).width(330.0).show(|ui| {
            kit::list_caption(ui, "Look something up, and ask about it");
            for tool in TOOLS {
                let row = Press::new(title(tool))
                    .with(icons::tool(tool))
                    .tip(about(tool))
                    .wide();
                if row.clicked(ui) {
                    acts.push(Act::Find(tool));
                }
            }
        });
        // The profile comes first, so that the tabulator goes from left to right.
        let end = if is_sending { 110.0 } else { 40.0 };
        ui.scope(|ui| {
            ui.set_max_width((ui.available_width() - end).max(0.0));
            profile(ui, app, acts);
        });
        from_right(ui, |ui| {
            if let Some(open) = running {
                let stop = Press::icon(icons::SQUARE, "Stop").kind(Kind::Soft);
                if stop.clicked(ui) {
                    acts.push(Act::Stop(open.id));
                }
            } else if is_sending {
                ui.add_space(8.0);
                spinner(ui, 16.0);
                Tone::Weak.small(ui, "Sending\u{2026}");
            } else {
                let is_empty = draft.is_none_or(|form| form.text.trim().is_empty());
                let kind = if is_empty { Kind::Soft } else { Kind::Primary };
                let send = Press::icon(icons::ARROW_UP, "Send").kind(kind);
                if send.enabled(draft.is_some()).clicked(ui) {
                    acts.push(Act::Submit);
                }
            }
        });
    });
}

/// Which profile answers. Within a conversation it stays the same.
fn profile(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    if app.open.is_some() {
        let name = clean_line(app.profile_here());
        if !name.is_empty() {
            kit::badge(ui, &name, Tone::Soft).on_hover_text("The profile of this conversation");
        }
        return;
    }
    let profiles = app.profiles.value.as_deref().unwrap_or_default();
    let chosen = clean_line(&app.form.profile);
    let shown = if chosen.is_empty() {
        "Choose a profile"
    } else {
        &chosen
    };
    let button = Press::new(shown)
        .with(icons::LAYERS)
        .named(format!("Profile {chosen}"))
        .tip("What is asked about, and which model answers")
        .show(ui);
    Popup::menu(&button).width(360.0).show(|ui| {
        kit::list_caption(ui, "Profile");
        ScrollArea::vertical().max_height(380.0).show(ui, |ui| {
            for profile in profiles {
                let is_chosen = profile.name.raw() == app.form.profile;
                if choice(ui, profile, is_chosen).clicked() {
                    acts.push(Act::Profile(profile.name.raw().to_owned()));
                }
            }
        });
        if let Some(note) = app.profiles.note() {
            Tone::Careful.small(ui, note);
        }
    });
}

/// A profile in the list, with what it is for.
fn choice(ui: &mut Ui, profile: &ProfileSummary, is_chosen: bool) -> Response {
    let palette = palette(ui);
    let name = profile.name.line();
    let about = profile.description.line();
    let missing = profile.missing_accounts.len();
    let (rect, _) = ui.allocate_exact_size(vec2(ui.available_width(), 50.0), Sense::hover());
    let row = kit::area(ui, Id::new(("profile", profile.name.raw())), rect, &name);
    if row.hovered() || is_chosen {
        ui.painter().rect_filled(rect, 9, palette.hover);
    }
    ring(ui, &row, 9);
    let left = rect.left() + 12.0;
    let room = rect.width() - 48.0;
    let line = pos2(left, rect.top() + 17.0);
    let font = egui::FontId::new(13.5, medium());
    let used = cut(ui, line, room, &name, font, palette.text);
    if missing > 0 {
        let text = "accounts are missing";
        let at = pos2(left + used + 8.0, line.y);
        let font = egui::FontId::proportional(12.0);
        cut(ui, at, room - used - 8.0, text, font, palette.careful);
    }
    let about = match &profile.model {
        Some(_) if !about.is_empty() => about,
        Some(model) => format!("Answered by {}", model.model.line()),
        None if about.is_empty() => "Only looks things up".into(),
        None => format!("Only looks things up. {about}"),
    };
    let line = pos2(left, rect.top() + 35.0);
    let font = egui::FontId::proportional(12.5);
    cut(ui, line, room, &about, font, palette.weak);
    if is_chosen {
        let at = pos2(rect.right() - 18.0, rect.center().y);
        paint_icon(ui, at, icons::CHECK, 16.0, palette.accent);
    }
    row
}

/// The one thing that matters most before asking.
fn note(ui: &mut Ui, app: &App) {
    if let Some(error) = app.draft().and_then(|form| form.error.as_ref()) {
        callout(ui, Tone::Bad, icons::ALERT, |ui| {
            Tone::Plain.show(ui, error.sentence());
        });
    } else if let Some(obstacle) = app.obstacle().filter(|_| app.open.is_none()) {
        callout(ui, Tone::Careful, icons::WARNING, |ui| {
            Tone::Plain.show(ui, obstacle);
        });
    } else {
        ui.vertical_centered(|ui| Tone::Weak.small(ui, PRIVATE));
    }
}

/// What the profile for new questions reads, and what is still missing for it.
pub fn about_profile(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    if let Some(note) = app.profiles.note() {
        Tone::Careful.show(ui, note);
    } else if app.profiles.value.as_ref().is_some_and(Vec::is_empty) {
        Tone::Careful.show(ui, "You may not use any profile.");
    }
    let Some(profile) = app.profile() else {
        return;
    };
    let Some(missing) = profile.missing() else {
        return;
    };
    callout(ui, Tone::Careful, icons::UNLINK, |ui| {
        Tone::Plain.show(ui, missing);
        ui.add_space(2.0);
        ui.horizontal_wrapped(|ui| {
            let all = Press::new("Link them").with(icons::LINK);
            if all.kind(Kind::Outline).small().clicked(ui) {
                acts.push(Act::Link(app.missing()));
            }
            if Press::new("See all accounts").small().clicked(ui) {
                acts.push(Act::Go(Place::Accounts));
            }
        });
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_name_of_a_tool_is_a_command() {
        assert_eq!(command("/open SHOP-12"), Some((Tool::Open, "SHOP-12")));
        assert_eq!(command("  /state \n"), Some((Tool::State, "")));
        assert_eq!(command("/rows\nrequests"), Some((Tool::Rows, "requests")));
        for text in ["open SHOP-12", "/opens x", "/", "/ open", "/etc/hosts", ""] {
            assert_eq!(command(text), None, "{text}");
        }
    }

    #[test]
    fn commands_are_suggested_until_the_first_word_is_written() {
        assert_eq!(commands("/").len(), TOOLS.len());
        assert_eq!(commands("/s"), [Tool::Search, Tool::State]);
        assert_eq!(commands("/open"), [Tool::Open]);
        for text in ["", "s", "/open ", "/x", " /open"] {
            assert_eq!(commands(text), [], "{text}");
        }
    }

    #[test]
    fn a_command_fills_the_fields_of_its_tool() {
        let mut finder = Finder::default();
        "old".clone_into(finder.value_mut(Field::Since));
        fill(&mut finder, Tool::Open, "docs/cancel.md");
        assert_eq!(finder.tool, Tool::Open);
        assert_eq!(finder.value(Field::Text), "docs/cancel.md");
        assert_eq!(finder.value(Field::Since), "");

        fill(&mut finder, Tool::Rows, "requests Status=500; Path~cancel");
        assert_eq!(finder.value(Field::Table), "requests");
        assert_eq!(finder.value(Field::Filters), "Status=500; Path~cancel");
        assert_eq!(finder.value(Field::Text), "");

        fill(&mut finder, Tool::Rows, "requests time out");
        assert_eq!(finder.value(Field::Text), "time out");
        assert_eq!(finder.value(Field::Filters), "");
    }
}
