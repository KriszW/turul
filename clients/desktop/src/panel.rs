//! What stands beside a conversation: things that are looked up, the sources of an answer,
//! and what is known about how it came to be.

use eframe::egui;
use egui::{Id, Key, Label, RichText, Ui, vec2};
use turul_sdk::Text;
use turul_sdk::app::{App, Load, Open, Section, TOOLS, about};
use turul_sdk::describe::{ESTIMATES, MORE, NO_USAGE, NOTHING, count, when};
use turul_sdk::models::{SentReport, Shown, ShownReport, Source, Tool, UsageReport};
use turul_sdk::text::clean_line;
use uuid::Uuid;

use crate::items::{self, Wish};
use crate::kit::{
    self, Kind, Press, block, callout, caption, first, from_right, input, link, pane, quoted,
    spinner, surface,
};
use crate::theme::{Tone, medium, palette};
use crate::turn::gaps;
use crate::{Act, icons};

const FIRST_TIME: &str = "Reading the sources. The first time, that can take minutes.";

/// What the panel shows when nothing has been opened in it.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Side {
    LookUp,
    /// How the answer to a question came to be.
    Details(Uuid, Section),
}

/// How the panel is shown this time.
pub struct Panel<'a> {
    pub side: Option<Side>,
    /// Tells pages apart, so that each scrolls on its own.
    pub key: u64,
    /// Whether the keys that scroll are meant for it.
    pub has_keys: bool,
    /// True until the first control has got the focus.
    pub fresh: &'a mut bool,
}

pub fn title(tool: Tool) -> &'static str {
    match tool {
        Tool::Search => "Search",
        Tool::Open => "Open",
        Tool::Files => "Files",
        Tool::Related => "Related",
        Tool::Impact => "Impact",
        Tool::History => "History",
        Tool::State => "State",
        Tool::Rows => "Rows",
    }
}

impl Panel<'_> {
    pub fn show(&mut self, ui: &mut Ui, app: &mut App, acts: &mut Vec<Act>) {
        self.head(ui, app, acts);
        if app.page().is_some() {
            self.page(ui, app, acts);
            return;
        }
        match self.side {
            Some(Side::LookUp) => self.finder(ui, app, acts),
            Some(Side::Details(id, section)) => self.details(ui, app, id, section, acts),
            None => {}
        }
    }

    fn head(&mut self, ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
        let page = app.page();
        let title = match (page, self.side) {
            (Some(page), _) => clean_line(&page.title),
            (_, Some(Side::Details(..))) => "How this answer came to be".into(),
            _ => "Look something up".into(),
        };
        kit::bar(ui, |ui| {
            if page.is_some() {
                let back = Press::icon(icons::ARROW_LEFT, "Back").show(ui);
                first(self.fresh, &back);
                if back.clicked() {
                    acts.push(Act::Back);
                }
            } else {
                ui.add_space(6.0);
            }
            from_right(ui, |ui| {
                if Press::icon(icons::CLOSE, "Close the panel").clicked(ui) {
                    acts.push(Act::ClosePanel);
                }
                if Press::icon(icons::REFRESH, "Read this again").clicked(ui) {
                    acts.push(Act::Reread);
                }
                let line = egui::Layout::left_to_right(egui::Align::Center);
                ui.with_layout(line, |ui| {
                    let text = RichText::new(&title).family(medium()).size(14.0);
                    ui.add(Label::new(text).truncate());
                });
            });
        });
    }

    // --- pages ------------------------------------------------------------------------

    fn page(&mut self, ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
        let Some(page) = app.page() else { return };
        let key = ("page", self.key);
        inside(ui, key, self.has_keys, |ui| {
            if page.found.loading && page.found.value.is_none() {
                waiting(ui, FIRST_TIME);
            } else if let Some(note) = page.found.note() {
                Tone::Careful.show(ui, note);
            }
            let Some(found) = &page.found.value else {
                return;
            };
            if found.items.is_empty() {
                Tone::Soft.show(ui, NOTHING);
            }
            if !found.gaps.is_empty() {
                callout(ui, Tone::Careful, icons::WARNING, |ui| {
                    gaps(ui, &found.gaps, ToOwned::to_owned);
                });
            }
            for (index, item) in found.items.iter().enumerate() {
                let opens = page.opens(index).is_some();
                let wish = block(ui, index, |ui| items::show(ui, item, opens, self.fresh));
                match wish {
                    Some(Wish::Open) => acts.push(Act::OpenItem(index)),
                    Some(Wish::Bring) => acts.push(Act::Bring(index)),
                    Some(Wish::Copy) => {
                        acts.push(Act::Copy(items::written(item), "What was found"));
                    }
                    None => {}
                }
            }
            if found.cut {
                Tone::Weak.show(ui, MORE);
            }
            ui.horizontal_wrapped(|ui| {
                for (name, part) in [
                    ("Lines after these", page.further()),
                    ("Whole file", page.whole()),
                ] {
                    if let Some(part) = part
                        && items::more(ui, name)
                    {
                        acts.push(Act::OpenPart(part));
                    }
                }
            });
        });
    }

    // --- looking things up ------------------------------------------------------------

    fn finder(&mut self, ui: &mut Ui, app: &mut App, acts: &mut Vec<Act>) {
        inside(ui, "finder", self.has_keys, |ui| {
            let finder = &mut app.finder;
            ui.horizontal_wrapped(|ui| {
                ui.spacing_mut().item_spacing = vec2(6.0, 6.0);
                for tool in TOOLS {
                    let button = Press::new(title(tool))
                        .with(icons::tool(tool))
                        .kind(Kind::Outline)
                        .chosen(finder.tool == tool)
                        .tip(about(tool))
                        .small();
                    if button.clicked(ui) {
                        acts.push(Act::Find(tool));
                    }
                }
            });
            Tone::Weak.show(ui, format!("Finds {}.", about(finder.tool)));
            ui.add_space(6.0);
            let enter = self.fields(ui, app);
            ui.add_space(6.0);
            if let Some(error) = &app.finder.error {
                callout(ui, Tone::Bad, icons::ALERT, |ui| {
                    Tone::Plain.show(ui, error.sentence());
                });
            }
            ui.horizontal(|ui| {
                let go = Press::new("Look it up").with(icons::SEARCH);
                if go.kind(Kind::Primary).clicked(ui) || enter {
                    acts.push(Act::LookItUp);
                }
                let profile = clean_line(app.profile_here());
                if !profile.is_empty() {
                    Tone::Weak.show(ui, format!("with the profile {profile}"));
                }
            });
            ui.add_space(14.0);
            sources(ui, app, acts);
        });
    }

    /// Returns whether Enter was pressed in a field.
    fn fields(&mut self, ui: &mut Ui, app: &mut App) -> bool {
        let mut enter = false;
        let finder = &mut app.finder;
        let tool = finder.tool;
        for field in finder.fields() {
            let name = kit::label(ui, field.label(tool));
            let text = input(finder.value_mut(*field))
                .id(Id::new(("look up", *field as usize)))
                .hint_text(field.example(tool));
            let text = link(ui.add(text)).labelled_by(name.id);
            first(self.fresh, &text);
            if text.changed() {
                finder.error = None;
            }
            if text.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter)) {
                // The field is needed again, after a mistake or on the way back.
                text.request_focus();
                enter = true;
            }
            ui.add_space(2.0);
        }
        enter
    }

    // --- how an answer came to be -----------------------------------------------------

    fn details(&mut self, ui: &mut Ui, app: &App, id: Uuid, section: Section, acts: &mut Vec<Act>) {
        ui.horizontal(|ui| {
            ui.add_space(16.0);
            ui.spacing_mut().item_spacing.x = 4.0;
            for part in [Section::Shown, Section::Sent, Section::Usage] {
                let tab = Press::new(part.title()).chosen(part == section).small();
                let tab = tab.show(ui);
                if part == section {
                    first(self.fresh, &tab);
                }
                if tab.clicked() {
                    acts.push(Act::Details(id, part));
                }
            }
        });
        let Some(open) = app.opened(id) else { return };
        let step = open.sent.value.as_ref().map(|sent| sent.step);
        let key = (id, section.title(), step);
        inside(ui, key, self.has_keys, |ui| {
            if let Some(question) = &open.question.value {
                Tone::Weak.show(ui, question.title.line());
            }
            details_of(ui, open, section, acts);
        });
    }
}

fn details_of(ui: &mut Ui, open: &Open, section: Section, acts: &mut Vec<Act>) {
    if section == Section::Usage {
        return told(ui, &open.usage, usage);
    }
    let question = open.question.value.as_ref();
    if let Some(reason) = question.and_then(|question| question.no_answer()) {
        Tone::Soft.show(ui, reason);
        return;
    }
    if section == Section::Shown {
        return told(ui, &open.shown, shown);
    }
    let (step, steps) = open.steps();
    if steps > 1 {
        ui.horizontal(|ui| {
            for (sign, name, by, is_there) in [
                (icons::LEFT, "Previous request", -1, step > 1),
                (icons::RIGHT, "Next request", 1, step < steps),
            ] {
                let button = Press::icon(sign, name).kind(Kind::Outline).small();
                if button.enabled(is_there).clicked(ui) {
                    acts.push(Act::Step(open.id, by));
                }
            }
            Tone::Soft.show(ui, format!("Request {step} of {steps}"));
        });
    }
    told(ui, &open.sent, sent);
}

/// The scrolling part of the panel, with room at its sides.
fn inside(
    ui: &mut Ui,
    key: impl std::hash::Hash + std::fmt::Debug,
    has_keys: bool,
    add: impl FnOnce(&mut Ui),
) {
    pane(ui, key, has_keys, |ui| {
        let frame = egui::Frame::new().inner_margin(egui::Margin {
            left: 16,
            right: 16,
            top: 6,
            bottom: 20,
        });
        frame.show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.spacing_mut().item_spacing.y = 8.0;
            add(ui);
        });
    });
}

fn waiting(ui: &mut Ui, text: &str) {
    ui.horizontal(|ui| {
        spinner(ui, 16.0);
        Tone::Soft.show(ui, text);
    });
}

// --- sources ---------------------------------------------------------------------------

fn sources(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    if app.profile_here().is_empty() {
        Tone::Careful.show(ui, "Choose a profile first.");
        return;
    }
    caption(ui, "What this profile can look things up in");
    let sources = &app.sources;
    if sources.loading && sources.value.is_none() {
        waiting(ui, FIRST_TIME);
    } else if let Some(note) = sources.note() {
        Tone::Careful.show(ui, note);
    }
    let Some(report) = &sources.value else {
        return;
    };
    if !report.gaps.is_empty() {
        callout(ui, Tone::Careful, icons::WARNING, |ui| {
            gaps(ui, &report.gaps, ToOwned::to_owned);
        });
    }
    for source in &report.sources {
        block(ui, source.name.raw(), |ui| one_source(ui, source, acts));
    }
}

fn one_source(ui: &mut Ui, source: &Source, acts: &mut Vec<Act>) {
    surface(ui, |ui| {
        let name = source.name.line();
        ui.horizontal_wrapped(|ui| {
            kit::icon(ui, icons::DATABASE, 15.0, Tone::Accent);
            kit::label(ui, &name);
            Tone::Weak.small(ui, source.kind.line());
        });
        let about = source.description.line();
        if !about.is_empty() {
            Tone::Soft.show(ui, about);
        }
        ui.horizontal_wrapped(|ui| {
            ui.spacing_mut().item_spacing = vec2(2.0, 2.0);
            for tool in source.tools.iter().filter(|tool| **tool != Tool::Rows) {
                let button = Press::new(title(*tool)).with(icons::tool(*tool)).small();
                let button = button.named(format!("{} in {name}", title(*tool)));
                if button.clicked(ui) {
                    acts.push(Act::Aim(*tool, source.name.clone(), None));
                }
            }
        });
        for table in &source.tables {
            let fields: Vec<_> = table.fields.iter().map(Text::line).collect();
            ui.horizontal_wrapped(|ui| {
                ui.spacing_mut().item_spacing.x = 6.0;
                let name = table.name.line();
                let button = Press::new(&name).with(icons::TABLE).tone(Tone::Plain);
                let button = button.small().tip(table.title.line());
                if button.clicked(ui) {
                    let (source, table) = (source.name.clone(), table.name.clone());
                    acts.push(Act::Aim(Tool::Rows, source, Some(table)));
                }
                Tone::Weak.small(ui, fields.join(", "));
            });
        }
    });
}

// --- the parts of a question -----------------------------------------------------------

/// What the server said about a part, and why it is not all.
fn told<T>(ui: &mut Ui, load: &Load<T>, show: impl FnOnce(&mut Ui, &T)) {
    if let Some(note) = load.note() {
        Tone::Careful.show(ui, note);
    }
    if let Some(value) = &load.value {
        show(ui, value);
    }
}

fn shown(ui: &mut Ui, report: &ShownReport) {
    kit::title(ui, "Shown to the model");
    let until = when(report.expires_at);
    let count = count(report.shown.len() as u64, "thing");
    let about =
        format!("{count}, with tokens for personal data. The server keeps this until {until}.");
    Tone::Weak.show(ui, about);
    let mut step = 0;
    for thing in &report.shown {
        if thing.step != step {
            step = thing.step;
            ui.add_space(4.0);
            caption(ui, format!("Step {step}"));
        }
        block(ui, ("shown", thing.id.raw()), |ui| one_shown(ui, thing));
    }
}

/// Something that the model was shown. Its text can be unfolded.
fn one_shown(ui: &mut Ui, thing: &Shown) {
    let id = ui.id().with("unfolded");
    let unfolded = ui.data_mut(|data| data.get_temp::<bool>(id).unwrap_or_default());
    let name = format!("{} {}", thing.id.line(), thing.about());
    let sign = if unfolded { icons::DOWN } else { icons::RIGHT };
    let row = Press::new(&name).with(sign).tone(Tone::Plain).tip(&name);
    if row.wide().small().clicked(ui) {
        ui.data_mut(|data| data.insert_temp(id, !unfolded));
    }
    if !unfolded {
        return;
    }
    quoted(ui, |ui| {
        for detail in &thing.details {
            let line = format!("{}: {}", detail.name.line(), detail.value);
            Tone::Weak.small(ui, line);
        }
        if !thing.columns.is_empty() {
            let columns: Vec<_> = thing.columns.iter().map(Text::line).collect();
            ui.monospace(columns.join(" | "));
            for row in &thing.rows {
                let cells: Vec<_> = row.iter().map(ToString::to_string).collect();
                ui.monospace(cells.join(" | "));
            }
        }
        let text = thing.text.as_str().trim_end();
        if !text.is_empty() {
            ui.monospace(text);
        }
    });
}

fn sent(ui: &mut Ui, report: &SentReport) {
    let about = format!(
        "This is request {} of {} as it was sent. The server keeps it until {}.",
        report.step,
        report.steps,
        when(report.expires_at)
    );
    Tone::Weak.show(ui, about);
    quoted(ui, |ui| ui.monospace(report.text.as_str()));
}

fn usage(ui: &mut Ui, report: &UsageReport) {
    if report.totals.is_empty() {
        Tone::Soft.show(ui, NO_USAGE);
        return;
    }
    for total in &report.totals {
        surface(ui, |ui| {
            kit::title(ui, total.name());
            Tone::Plain.show(ui, total.cost());
            Tone::Soft.show(ui, total.tokens());
        });
    }
    if let Some(unreported) = report.unreported() {
        Tone::Careful.show(ui, unreported);
    }
    caption(ui, "Calls");
    for call in &report.calls {
        Tone::Soft.show(ui, call.about());
    }
    ui.add_space(4.0);
    Tone::Weak.show(ui, ESTIMATES);
}

/// The ground behind the panel.
pub fn frame(ui: &Ui) -> egui::Frame {
    egui::Frame::new().fill(palette(ui).base)
}
