//! Things that were found: files, tickets, changes, mails and rows.

use eframe::egui;
use egui::{Grid, Label, RichText, Ui};
use turul_sdk::Text;
use turul_sdk::describe::when;
use turul_sdk::models::Item;

use crate::code::{self, Language};
use crate::kit::{self, Kind, Press, quoted, sideways, surface};
use crate::theme::{Tone, palette, semibold};
use crate::{icons, rich};

/// What a person wants to do with something that was found.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Wish {
    Open,
    /// Bring it along with the question in the field.
    Bring,
    Copy,
}

/// Shows one thing. `opens` is true when there is more of it to see.
pub fn show(ui: &mut Ui, item: &Item, opens: bool, fresh: &mut bool) -> Option<Wish> {
    surface(ui, |ui| {
        let wish = head(ui, item, opens, fresh);
        facts(ui, item);
        if !item.columns.is_empty() {
            ui.add_space(4.0);
            quoted(ui, |ui| table(ui, item));
        }
        if !item.text.as_str().trim().is_empty() {
            ui.add_space(4.0);
            quoted(ui, |ui| text(ui, item));
        }
        wish
    })
}

fn head(ui: &mut Ui, item: &Item, opens: bool, fresh: &mut bool) -> Option<Wish> {
    let mut wish = None;
    let heading = item.heading();
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 4.0;
        let sign = icons::kind(&item.kind.line());
        // The buttons come first, so that a long name leaves room for them.
        let room = (ui.available_width() - 68.0).max(60.0);
        ui.allocate_ui_with_layout(
            egui::vec2(room, 28.0),
            egui::Layout::left_to_right(egui::Align::Center),
            |ui| {
                if opens {
                    let link = Press::new(&heading).with(sign).tone(Tone::Accent).small();
                    let link = link.tip(&heading).show(ui);
                    kit::first(fresh, &link);
                    if link.clicked() {
                        wish = Some(Wish::Open);
                    }
                } else {
                    kit::icon(ui, sign, 15.0, Tone::Accent);
                    ui.add_space(4.0);
                    let title = RichText::new(&heading).family(semibold()).size(13.5);
                    ui.add(Label::new(title).truncate());
                }
            },
        );
        kit::from_right(ui, |ui| {
            let bring = Press::icon(icons::TALK, "Ask about this").about(&heading);
            if bring.small().clicked(ui) {
                wish = Some(Wish::Bring);
            }
            let copy = Press::icon(icons::COPY, "Copy").about(&heading);
            if copy.small().clicked(ui) {
                wish = Some(Wish::Copy);
            }
        });
    });
    wish
}

/// What is known about it besides its text.
fn facts(ui: &mut Ui, item: &Item) {
    let title = item.title.line();
    if !title.is_empty() && !item.place.line().starts_with(&title) {
        Tone::Plain.show(ui, title);
    }
    let mut line: Vec<_> = item.at.map(when).into_iter().collect();
    // The last fact says which part of it is shown.
    line.extend(item.cut.then(|| item.facts().pop()).flatten());
    if !line.is_empty() {
        Tone::Weak.small(ui, line.join(" \u{b7} "));
    }
    if !item.details.is_empty() {
        details(ui, item);
    }
    if let Some(url) = &item.url {
        Tone::Weak.small(ui, url.line());
    }
}

/// Names on the left, as wide as the longest of them, and values on the right.
fn details(ui: &mut Ui, item: &Item) {
    let font = egui::TextStyle::Small.resolve(ui.style());
    let palette = palette(ui);
    let names = item.details.keys().map(|name| {
        let name = name.line();
        kit::one_line(ui, &name, font.clone(), palette.weak, 150.0)
    });
    let names: Vec<_> = names.collect();
    let widest = names.iter().map(|name| name.size().x).fold(0.0, f32::max);
    ui.scope(|ui| {
        ui.spacing_mut().item_spacing.y = 3.0;
        for (name, (_, value)) in names.into_iter().zip(&item.details) {
            ui.horizontal_top(|ui| {
                let left = widest - name.size().x + 14.0;
                ui.spacing_mut().item_spacing.x = 0.0;
                ui.add(Label::new(name));
                ui.add_space(left);
                ui.vertical(|ui| Tone::Soft.small(ui, value.to_string()));
            });
        }
    });
}

fn text(ui: &mut Ui, item: &Item) {
    let place = item.place.line();
    match item.kind.as_str() {
        "file" | "relationship" => {
            let lines = item.lines();
            let first = lines.first().and_then(|(number, _)| *number);
            let language = Language::of(&place);
            code::show(ui, &joined(item), language, first);
        }
        "diff" => code::show(ui, &joined(item), Language::Diff, None),
        "commit" | "state" | "files" | "comparison" => {
            code::show(ui, &joined(item), Language::Plain, None);
        }
        _ => {
            rich::show(ui, item.text.as_str().trim_end(), |_| {});
        }
    }
}

/// Its lines without anything that would change how others look.
fn joined(item: &Item) -> String {
    let lines = item.lines();
    let lines = lines.iter().map(|(_, line)| Text::from(*line).code());
    lines.collect::<Vec<_>>().join("\n")
}

fn table(ui: &mut Ui, item: &Item) {
    let (columns, rows) = item.table();
    sideways(ui, "table", |ui| {
        // Longer cells get more lines.
        let grid = Grid::new("rows")
            .striped(true)
            .spacing([18.0, 5.0])
            .max_col_width(420.0);
        grid.show(ui, |ui| {
            for column in columns {
                let name = RichText::new(column).family(semibold()).size(12.5);
                ui.label(name);
            }
            ui.end_row();
            for row in rows {
                for cell in row {
                    let colour = palette(ui).text;
                    ui.label(RichText::new(cell).monospace().color(colour));
                }
                ui.end_row();
            }
        });
    });
}

/// It as a text that can go into a mail or a ticket.
pub fn written(item: &Item) -> String {
    let mut parts = vec![item.heading()];
    parts.extend(item.facts());
    let (columns, rows) = item.table();
    if !columns.is_empty() {
        parts.push(columns.join("\t"));
        parts.extend(rows.iter().map(|row| row.join("\t")));
    }
    let text = item.text.as_str().trim_end();
    if !text.trim().is_empty() {
        parts.push(format!("\n{text}"));
    }
    parts.join("\n")
}

/// The button that shows more of what was found.
pub fn more(ui: &mut Ui, name: &str) -> bool {
    Press::new(name).kind(Kind::Outline).small().clicked(ui)
}
