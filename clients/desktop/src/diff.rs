//! The two sides of a file next to each other.

use eframe::egui;
use egui::{
    Align2, Color32, ComboBox, FontId, Key, Rect, ScrollArea, Sense, TextStyle, Ui, WidgetInfo,
    WidgetType, pos2, vec2,
};
use turul_sdk::Text;
use turul_sdk::describe::{FILE_CUT, Rank};
use turul_sdk::models::{Diff, DiffRow, Review, RowKind};

use crate::Window;
use crate::look::{Tone, pressed, scroll_keys};
use crate::review::Look;

/// What a person wants to look at next.
enum Turn {
    File(isize),
    Path(Text),
    Source(Text),
    NextSource,
    NextClaim,
}

impl Window {
    pub fn diff(&mut self, ui: &mut Ui, review: &Review) {
        let turn = self.diff_head(ui, review);
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        if let Some(note) = open.diff.note() {
            Tone::Careful.show(ui, note);
        } else if open.diff.loading {
            Tone::Busy.show(ui, "Loading\u{2026}");
        }
        if let Some(diff) = &open.diff.value {
            if diff.files.is_empty() {
                ui.label("Nothing changed here.");
            }
            if diff.truncated {
                Tone::Careful.show(ui, FILE_CUT);
            }
            if let Some(note) = &diff.note {
                Tone::Weak.show(ui, note.line());
            }
            if open.has_file() {
                if !open.diff.loading
                    && let Some(claim) = look.jump.take()
                {
                    look.row = diff.place_of(&claim).map(|row| row.saturating_sub(3));
                }
                if matches!(turn, Some(Turn::NextClaim)) {
                    look.row = diff.next_claim(look.top);
                }
                rows(ui, diff, review, look);
            }
        }
        let has_turned = match turn {
            Some(Turn::File(by)) => self.app.turn_file(by),
            Some(Turn::NextSource) => self.app.turn_source(),
            Some(Turn::Source(source)) => {
                self.app.show_file(Some(source), None);
                true
            }
            Some(Turn::Path(path)) => {
                let open = self.app.open.as_ref();
                let diff = open.and_then(|open| open.diff.value.as_ref());
                let source = diff.map(|diff| diff.source.clone());
                self.app.show_file(source, Some(path));
                true
            }
            Some(Turn::NextClaim) | None => false,
        };
        if has_turned && let Some(look) = &mut self.look {
            look.sideways = 0.0;
            look.row = Some(0);
        }
    }

    /// The names of the source and the file, and the ways to others.
    fn diff_head(&mut self, ui: &mut Ui, review: &Review) -> Option<Turn> {
        let open = self.app.open.as_ref()?;
        let mut turn = None;
        let key = |key| !ui.ctx().text_edit_focused() && pressed(ui, key);
        for (name, wanted) in [
            (Key::N, Turn::File(1)),
            (Key::P, Turn::File(-1)),
            (Key::S, Turn::NextSource),
            (Key::F, Turn::NextClaim),
        ] {
            if key(name) {
                turn = Some(wanted);
            }
        }
        let diff = open.diff.value.as_ref();
        let source = open.file.0.as_ref().or(diff.map(|diff| &diff.source));
        ui.horizontal_wrapped(|ui| {
            let source = source.map(Text::line).unwrap_or_default();
            if review.pins.len() > 1 {
                let list = ComboBox::from_id_salt("source").selected_text(&source);
                list.show_ui(ui, |ui| {
                    for pin in &review.pins {
                        let name = pin.source.line();
                        if ui.selectable_label(name == source, name).clicked() {
                            turn = Some(Turn::Source(pin.source.clone()));
                        }
                    }
                });
            } else {
                ui.strong(source);
            }
            let files = diff.map(|diff| diff.files.as_slice()).unwrap_or_default();
            let at = open.file_index();
            if let Some(file) = at.and_then(|at| files.get(at)) {
                let width = (ui.available_size_before_wrap().x - 20.0).clamp(160.0, 460.0);
                let list = ComboBox::from_id_salt("file")
                    .selected_text(file.about())
                    .width(width)
                    .truncate();
                list.show_ui(ui, |ui| {
                    for (index, file) in files.iter().enumerate() {
                        let choice = ui.selectable_label(Some(index) == at, file.about());
                        if choice.clicked() {
                            turn = Some(Turn::Path(file.path.clone()));
                        }
                    }
                });
            }
            if files.len() > 1 {
                if ui.button("Previous file").clicked() {
                    turn = Some(Turn::File(-1));
                }
                if ui.button("Next file").clicked() {
                    turn = Some(Turn::File(1));
                }
            }
            if diff.is_some_and(|diff| diff.next_claim(0).is_some())
                && ui.button("Next finding").clicked()
            {
                turn = Some(Turn::NextClaim);
            }
        });
        turn
    }
}

/// How the lines of a file are painted.
struct Sides {
    font: FontId,
    /// How wide one character is.
    letter: f32,
    /// How wide a line number with its sign is.
    number: f32,
    /// How far both sides are scrolled.
    sideways: f32,
}

fn rows(ui: &mut Ui, diff: &Diff, review: &Review, look: &mut Look) {
    let font = TextStyle::Monospace.resolve(ui.style());
    let letter = ui.fonts_mut(|fonts| fonts.glyph_width(&font, '0'));
    let height = ui.fonts_mut(|fonts| fonts.row_height(&font)) + 2.0;
    let numbers = diff
        .rows
        .iter()
        .flat_map(|row| [row.base_line, row.head_line]);
    let digits = numbers.flatten().max().unwrap_or(0).to_string().len();
    let texts = diff
        .rows
        .iter()
        .flat_map(|row| [&row.base_text, &row.head_text]);
    // A tab counts as four, which is what `Text::code` makes of it.
    let columns = |text: &Text| {
        text.raw()
            .chars()
            .map(|c| if c == '\t' { 4 } else { 1 })
            .sum()
    };
    let longest: usize = texts.flatten().map(columns).max().unwrap_or(0);

    let bottom = 22.0;
    let body = (ui.available_height() - bottom - ui.spacing().scroll.bar_width - 12.0).max(height);
    let keys = scroll_keys(ui, body);
    let wheel = ui.input(|input| input.smooth_scroll_delta().x);
    look.sideways -= wheel;
    look.sideways += keys.x;

    let sides = Sides {
        letter,
        number: letter * (digits.max(3) as f32 + 2.5),
        sideways: look.sideways.max(0.0),
        font,
    };
    let width = ui.available_width();
    let area = ScrollArea::vertical()
        .id_salt(("diff", &diff.source, diff.selected))
        .max_height(body)
        .auto_shrink(false);
    ui.spacing_mut().item_spacing.y = 0.0;
    let area = match look.row.take() {
        Some(row) => area.vertical_scroll_offset(row as f32 * height),
        None => area,
    };
    let mut claims = Vec::new();
    let half = (width / 2.0 - ui.spacing().scroll.bar_width).max(1.0);
    area.show_rows(ui, height, diff.rows.len(), |ui, shown| {
        if keys.y != 0.0 {
            ui.scroll_with_delta_animation(
                vec2(0.0, -keys.y),
                egui::style::ScrollAnimation::none(),
            );
        }
        let clip = ui.clip_rect();
        for (place, row) in shown.clone().zip(&diff.rows[shown]) {
            let ranks = row.findings.iter().filter_map(|claim| review.claim(claim));
            let rank = ranks.map(|(rank, _)| rank).next();
            let rect = sides.show(ui, row, rank, place, height);
            // Rows are drawn beyond the edges too, so that scrolling is smooth.
            if clip.contains(rect.center()) {
                if claims.is_empty() && look.top != place && rect.top() - clip.top() < height {
                    look.top = place;
                }
                claims.extend(&row.findings);
            }
        }
    });

    // The bar below the code moves both sides.
    let room = half - sides.number;
    let hidden = (longest as f32 * letter + letter - room).max(0.0);
    look.sideways = look.sideways.clamp(0.0, hidden);
    if hidden > 0.0 {
        let bar = ScrollArea::horizontal()
            .id_salt("sideways")
            .auto_shrink([false, true])
            .horizontal_scroll_offset(look.sideways);
        let bar = bar.show(ui, |ui| ui.allocate_space(vec2(width + hidden, 6.0)));
        look.sideways = bar.state.offset.x;
    }
    if let Some((rank, claim)) = claims.into_iter().find_map(|claim| review.claim(claim)) {
        let text = format!("* {}: {}", rank.name(), claim.title.line());
        ui.add(egui::Label::new(egui::RichText::new(text).strong()).truncate());
    }
}

impl Sides {
    fn show(
        &self,
        ui: &mut Ui,
        row: &DiffRow,
        rank: Option<Rank>,
        place: usize,
        height: f32,
    ) -> Rect {
        let (_, rect) = ui.allocate_space(vec2(ui.available_width(), height));
        // Without the keyboard: there can be thousands of rows.
        let response = ui.interact(rect, ui.id().with(("row", place)), Sense::CLICK);
        let says = describe(row, rank);
        response.widget_info(|| WidgetInfo::labeled(WidgetType::Label, true, &says));
        response.context_menu(|ui| {
            for (name, text) in [
                ("Copy the old line", &row.base_text),
                ("Copy the new line", &row.head_text),
            ] {
                if let Some(text) = text
                    && ui.button(name).clicked()
                {
                    ui.copy_text(text.code());
                }
            }
        });
        let middle = rect.center().x;
        let (left, right) = rect.split_left_right_at_x(middle);
        let painter = ui.painter();
        if row.kind == RowKind::Gap {
            let colour = Tone::Weak.colour(ui);
            let centre = rect.center();
            painter.text(
                centre,
                Align2::CENTER_CENTER,
                "\u{2026}",
                self.font.clone(),
                colour,
            );
            return rect;
        }
        let (base, head) = signs(row.kind);
        self.half(ui, left, base, row.base_line, row.base_text.as_ref());
        self.half(ui, right, head, row.head_line, row.head_text.as_ref());
        let line = ui.visuals().widgets.noninteractive.bg_stroke;
        painter.vline(middle, rect.y_range(), line);
        if let Some(rank) = rank {
            let tone = match rank {
                Rank::Finding => Tone::Bad,
                Rank::Signal => Tone::Careful,
                Rank::Refuted => Tone::Weak,
            };
            let mark = Rect::from_min_size(rect.min, vec2(4.0, height));
            painter.rect_filled(mark, 0, tone.colour(ui));
        }
        rect
    }

    fn half(&self, ui: &Ui, rect: Rect, sign: char, line: Option<u64>, text: Option<&Text>) {
        let painter = ui.painter_at(rect);
        let tone = match sign {
            '-' => Tone::Bad,
            '+' => Tone::Good,
            '~' => Tone::Careful,
            _ => Tone::Plain,
        };
        if tone != Tone::Plain {
            painter.rect_filled(rect, 0, tone.colour(ui).gamma_multiply(0.14));
        }
        let paint = |x: f32, align: Align2, text: String, colour: Color32| {
            let at = pos2(x, rect.center().y);
            ui.painter_at(rect)
                .text(at, align, text, self.font.clone(), colour);
        };
        let start = rect.left() + self.number;
        if let Some(line) = line {
            let end = start - self.letter * 1.5;
            paint(
                end,
                Align2::RIGHT_CENTER,
                line.to_string(),
                Tone::Weak.colour(ui),
            );
        }
        paint(
            start - self.letter,
            Align2::LEFT_CENTER,
            sign.into(),
            tone.colour(ui),
        );
        if let Some(text) = text {
            let code = Rect::from_min_max(pos2(start + 2.0, rect.top()), rect.max);
            let at = pos2(code.left() - self.sideways, rect.center().y);
            let colour = Tone::Plain.colour(ui);
            let painter = painter.with_clip_rect(code.intersect(painter.clip_rect()));
            painter.text(
                at,
                Align2::LEFT_CENTER,
                text.code(),
                self.font.clone(),
                colour,
            );
        }
    }
}

fn signs(kind: RowKind) -> (char, char) {
    match kind {
        RowKind::Same | RowKind::Gap => (' ', ' '),
        RowKind::Changed => ('~', '~'),
        RowKind::Added => (' ', '+'),
        RowKind::Removed => ('-', ' '),
    }
}

/// What a screen reader says about a row.
fn describe(row: &DiffRow, rank: Option<Rank>) -> String {
    let side = |name: &str, line: Option<u64>, text: &Option<Text>| {
        let text = text.as_ref().map(Text::code).unwrap_or_default();
        line.map(|line| format!("{name} {line}: {text}"))
    };
    let base = side("old", row.base_line, &row.base_text);
    let head = side("new", row.head_line, &row.head_text);
    let mut parts = match row.kind {
        RowKind::Gap => vec!["lines left out".to_owned()],
        RowKind::Same => head.into_iter().collect(),
        _ => base.into_iter().chain(head).collect(),
    };
    if let Some(rank) = rank {
        parts.push(match rank {
            Rank::Refuted => "a refuted claim points here".into(),
            _ => format!("a {} points here", rank.name()),
        });
    }
    parts.join("; ")
}
