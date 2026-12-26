//! Looking things up: what to look for, and the things that were found.

use eframe::egui;
use egui::{Align, Frame, Grid, Id, Key, Label, RichText, TextEdit, Ui};
use turul_sdk::Text;
use turul_sdk::app::{TOOLS, about};
use turul_sdk::describe::{MORE, NOTHING};
use turul_sdk::models::{Item, Tool};

use crate::Window;
use crate::look::{self, Tone, block, pane, pressed, sideways};
use crate::question::gaps;

const FIRST_TIME: &str = "Reading the sources. The first time, that can take minutes.";

/// What a person wants to do with a page.
enum Act {
    Back,
    Refresh,
    Further,
    Whole,
    Open(usize),
}

fn title(tool: Tool) -> String {
    let name = tool.to_string();
    let (first, rest) = name.split_at(1);
    first.to_uppercase() + rest
}

impl Window {
    // --- the finder -------------------------------------------------------------------

    pub fn finder(&mut self, ui: &mut Ui) {
        pane(ui, "finder", |ui| {
            ui.heading("Look something up");
            let finder = &mut self.app.finder;
            ui.horizontal_wrapped(|ui| {
                for tool in TOOLS {
                    let is_chosen = finder.tool == tool;
                    if ui.selectable_label(is_chosen, title(tool)).clicked() {
                        finder.tool = tool;
                        finder.error = None;
                    }
                }
            });
            Tone::Weak.show(ui, about(finder.tool));
            let enter = self.fields(ui);
            ui.horizontal_wrapped(|ui| {
                self.choose_profile(ui);
                if look::link(ui.button("Look it up")).clicked() || enter {
                    self.app.look_up();
                }
            });
            if let Some(error) = &self.app.finder.error {
                Tone::Bad.show(ui, error.sentence());
            }
            self.about_profile(ui);
            ui.separator();
            self.sources(ui);
        });
    }

    /// Returns whether Enter was pressed in a field.
    fn fields(&mut self, ui: &mut Ui) -> bool {
        let mut enter = false;
        let finder = &mut self.app.finder;
        let tool = finder.tool;
        Grid::new("fields").num_columns(2).show(ui, |ui| {
            for field in finder.fields() {
                let name = ui.label(field.label(tool));
                let width = ui.available_width().clamp(140.0, 480.0);
                let text = TextEdit::singleline(finder.value_mut(*field))
                    .id(Id::new(("look up", *field as usize)))
                    .hint_text(field.example(tool))
                    .desired_width(width);
                let text = look::link(ui.add(text)).labelled_by(name.id);
                look::first(&mut self.fresh, &text);
                if text.changed() {
                    finder.error = None;
                }
                if text.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter)) {
                    // The field is needed again, after a mistake or on the way back.
                    text.request_focus();
                    enter = true;
                }
                ui.end_row();
            }
        });
        enter
    }

    fn sources(&mut self, ui: &mut Ui) {
        if self.app.form.profile.is_empty() {
            return;
        }
        ui.horizontal_wrapped(|ui| {
            ui.strong("What this profile can look things up in");
            if look::link(ui.button("Refresh sources")).clicked() {
                self.app.refresh_sources();
            }
        });
        let sources = &self.app.sources;
        if sources.loading && sources.value.is_none() {
            Tone::Busy.show(ui, FIRST_TIME);
        } else if let Some(note) = sources.note() {
            Tone::Careful.show(ui, note);
        }
        let Some(sources) = &sources.value else {
            return;
        };
        for line in sources.plain().lines().filter(|line| !line.is_empty()) {
            match line.strip_prefix("## ") {
                Some(name) => ui.strong(name),
                None => ui.label(line),
            };
        }
    }

    // --- pages ------------------------------------------------------------------------

    pub fn keys_of_page(&mut self, ui: &Ui) {
        if pressed(ui, Key::M) {
            self.act(&Act::Further);
        }
        if pressed(ui, Key::W) {
            self.act(&Act::Whole);
        }
    }

    fn act(&mut self, act: &Act) {
        let Some(page) = self.app.page() else { return };
        let part = match act {
            Act::Further => page.further(),
            Act::Whole => page.whole(),
            Act::Back => {
                self.app.back();
                None
            }
            Act::Refresh => {
                self.app.refresh_page();
                None
            }
            Act::Open(index) => {
                self.app.open_item(*index);
                None
            }
        };
        if let Some(part) = part {
            self.app.open_part(part);
        }
    }

    pub fn page(&mut self, ui: &mut Ui) {
        let Some(page) = self.app.page() else { return };
        let mut act = None;
        ui.horizontal_wrapped(|ui| {
            for (name, does, is_there) in [
                ("Back", Act::Back, true),
                ("Refresh", Act::Refresh, true),
                ("Lines after these", Act::Further, page.further().is_some()),
                ("Whole file", Act::Whole, page.whole().is_some()),
            ] {
                if is_there && ui.button(name).clicked() {
                    act = Some(does);
                }
            }
        });
        let title = RichText::new(&page.title).heading();
        ui.add(Label::new(title).truncate());
        if page.found.loading && page.found.value.is_none() {
            Tone::Busy.show(ui, FIRST_TIME);
        } else if let Some(note) = page.found.note() {
            Tone::Careful.show(ui, note);
        }
        if let Some(found) = &page.found.value {
            let key = self.views.last().map_or(0, |view| view.key);
            pane(ui, ("page", key), |ui| {
                if found.items.is_empty() {
                    ui.label(NOTHING);
                }
                gaps(ui, &found.gaps, ToOwned::to_owned);
                for (index, item) in found.items.iter().enumerate() {
                    let opens = page.opens(index).is_some();
                    block(ui, index, |ui| {
                        if one(ui, item, opens, &mut self.fresh) {
                            act = Some(Act::Open(index));
                        }
                    });
                }
                if found.cut {
                    Tone::Weak.show(ui, MORE);
                }
            });
        }
        if let Some(act) = act {
            self.act(&act);
        }
    }
}

/// Shows one thing that was found. Returns whether the person wants to open it.
fn one(ui: &mut Ui, item: &Item, opens: bool, fresh: &mut bool) -> bool {
    let mut wanted = false;
    Frame::group(ui.style()).show(ui, |ui| {
        ui.set_width(ui.available_width());
        if opens {
            let link = look::text_link(ui, item.heading());
            look::first(fresh, &link);
            wanted = link.clicked();
        } else {
            ui.strong(item.heading());
        }
        for fact in item.facts() {
            Tone::Weak.show(ui, fact);
        }
        if !item.columns.is_empty() {
            quoted(ui, |ui| table(ui, item));
        }
        if !item.text.as_str().trim().is_empty() {
            quoted(ui, |ui| match item.kind.as_str() {
                "file" | "relationship" => code(ui, item),
                _ => {
                    ui.label(item.text.as_str().trim_end());
                }
            });
        }
    });
    wanted
}

/// Its own background keeps a text of others from passing for something that Turul says.
fn quoted(ui: &mut Ui, add: impl FnOnce(&mut Ui)) {
    let fill = ui.visuals().extreme_bg_color;
    Frame::new().fill(fill).inner_margin(6).show(ui, |ui| {
        ui.set_width(ui.available_width());
        add(ui);
    });
}

fn code(ui: &mut Ui, item: &Item) {
    let lines = item.lines();
    let numbers: Vec<_> = lines
        .iter()
        .filter_map(|(number, _)| number.map(|number| number.to_string()))
        .collect();
    let texts: Vec<_> = lines
        .iter()
        .map(|(_, line)| Text::from(*line).code())
        .collect();
    ui.horizontal_top(|ui| {
        if !numbers.is_empty() {
            let numbers = RichText::new(numbers.join("\n")).monospace().weak();
            let numbers = Label::new(numbers).halign(Align::RIGHT);
            ui.add(numbers.selectable(false));
        }
        sideways(ui, "code", |ui| {
            let texts = RichText::new(texts.join("\n")).monospace();
            ui.add(Label::new(texts).extend());
        });
    });
}

fn table(ui: &mut Ui, item: &Item) {
    let (columns, rows) = item.table();
    sideways(ui, "table", |ui| {
        // Longer cells get more lines.
        let grid = Grid::new("rows").striped(true).max_col_width(420.0);
        grid.show(ui, |ui| {
            for column in columns {
                ui.strong(column);
            }
            ui.end_row();
            for row in rows {
                for cell in row {
                    ui.label(cell);
                }
                ui.end_row();
            }
        });
    });
}
