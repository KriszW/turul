//! Colours, fonts and spacing.

use std::sync::Arc;

use eframe::egui;
use egui::epaint::Shadow;
use egui::epaint::text::VariationCoords;
use egui::style::{ScrollStyle, WidgetVisuals};
use egui::{
    Color32, CornerRadius, FontData, FontDefinitions, FontFamily, FontId, FontTweak, Label, Margin,
    Response, RichText, Stroke, TextStyle, Theme, Ui, Visuals, vec2,
};
use turul_sdk::models::JobState;

const INTER: &[u8] = include_bytes!("../assets/InterVariable.ttf");
const MONO: &[u8] = include_bytes!("../assets/JetBrainsMono.ttf");
const ICONS: &[u8] = include_bytes!("../assets/lucide-subset.ttf");

/// The height of a line in a text that people read.
pub const LINE: f32 = 23.0;
/// The height of a line of code.
pub const CODE_LINE: f32 = 19.0;

const fn hex(rgb: u32) -> Color32 {
    let [_, r, g, b] = rgb.to_be_bytes();
    Color32::from_rgb(r, g, b)
}

/// The colours of one theme.
pub struct Palette {
    pub base: Color32,
    /// Behind the list of conversations.
    pub side: Color32,
    pub raised: Color32,
    pub hover: Color32,
    pub line: Color32,
    pub text: Color32,
    pub soft: Color32,
    pub weak: Color32,
    /// Behind what a person asked.
    pub bubble: Color32,
    /// Behind texts of others, such as code and tickets.
    pub quote: Color32,
    pub accent: Color32,
    pub on_accent: Color32,
    pub good: Color32,
    pub careful: Color32,
    pub bad: Color32,
    pub busy: Color32,
    pub select: Color32,
    pub comment: Color32,
    pub string: Color32,
    pub number: Color32,
    pub keyword: Color32,
    pub kind: Color32,
    pub added: Color32,
    pub removed: Color32,
}

pub const DARK: Palette = Palette {
    base: hex(0x1a_1a_1c),
    side: hex(0x14_14_16),
    raised: hex(0x24_24_27),
    hover: hex(0x2c_2c_30),
    line: hex(0x30_30_35),
    text: hex(0xec_ec_ee),
    soft: hex(0xb4_b4_bb),
    weak: hex(0x92_92_9b),
    bubble: hex(0x2a_2a_2e),
    quote: hex(0x13_13_15),
    accent: hex(0xe0_a4_58),
    on_accent: hex(0x1b_14_08),
    good: hex(0x7f_cf_8f),
    careful: hex(0xe5_b5_67),
    bad: hex(0xf2_85_7f),
    busy: hex(0x8a_b8_f5),
    select: hex(0x5a_44_22),
    comment: hex(0x8b_90_9b),
    string: hex(0xa5_d0_8a),
    number: hex(0xe0_a8_7a),
    keyword: hex(0xc4_a5_f0),
    kind: hex(0x7f_c4_d8),
    added: hex(0x16_2b_1c),
    removed: hex(0x36_1a_1b),
};

pub const LIGHT: Palette = Palette {
    base: hex(0xff_ff_ff),
    side: hex(0xf7_f6_f3),
    raised: hex(0xff_ff_ff),
    hover: hex(0xec_ea_e5),
    line: hex(0xe2_e0_da),
    text: hex(0x1f_1f_1d),
    soft: hex(0x55_53_4e),
    weak: hex(0x66_64_5e),
    bubble: hex(0xf1_ef_e9),
    quote: hex(0xf8_f7_f4),
    accent: hex(0x96_58_0f),
    on_accent: hex(0xff_ff_ff),
    good: hex(0x1b_6e_33),
    careful: hex(0x87_50_00),
    bad: hex(0xb4_20_1e),
    busy: hex(0x1a_5a_a8),
    select: hex(0xf6_dd_b8),
    comment: hex(0x65_66_6e),
    string: hex(0x2f_6b_1f),
    number: hex(0x93_4a_0b),
    keyword: hex(0x6f_3f_b5),
    kind: hex(0x0d_62_7a),
    added: hex(0xe3_f4_e6),
    removed: hex(0xfb_e6_e5),
};

/// The colours that are in use now.
pub fn palette(ui: &Ui) -> &'static Palette {
    of(ui.visuals().dark_mode)
}

pub fn of(dark: bool) -> &'static Palette {
    if dark { &DARK } else { &LIGHT }
}

/// What a colour says. The words say it too, so nobody has to see the colours.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tone {
    Plain,
    Soft,
    Weak,
    Accent,
    Good,
    Careful,
    Bad,
    Busy,
}

impl Tone {
    pub fn colour(self, ui: &Ui) -> Color32 {
        let palette = palette(ui);
        match self {
            Self::Plain => palette.text,
            Self::Soft => palette.soft,
            Self::Weak => palette.weak,
            Self::Accent => palette.accent,
            Self::Good => palette.good,
            Self::Careful => palette.careful,
            Self::Bad => palette.bad,
            Self::Busy => palette.busy,
        }
    }

    /// Shows a line or paragraph.
    pub fn show(self, ui: &mut Ui, text: impl Into<String>) -> Response {
        let text = RichText::new(text).color(self.colour(ui));
        ui.add(Label::new(text).wrap())
    }

    /// Shows a remark in small letters.
    pub fn small(self, ui: &mut Ui, text: impl Into<String>) -> Response {
        let text = RichText::new(text).small().color(self.colour(ui));
        ui.add(Label::new(text).wrap())
    }
}

/// How a question is going. Only an answer looks good: finding nothing does not.
pub fn tone_of(state: JobState, statements: Option<u64>) -> Tone {
    match (state, statements) {
        (JobState::Queued | JobState::Running, _) => Tone::Busy,
        (JobState::Completed, None | Some(0)) => Tone::Careful,
        (JobState::Completed, _) => Tone::Good,
        (JobState::Failed | JobState::Interrupted | JobState::Cancelled, _) => Tone::Bad,
    }
}

pub fn medium() -> FontFamily {
    FontFamily::Name("medium".into())
}

pub fn semibold() -> FontFamily {
    FontFamily::Name("semibold".into())
}

pub fn icons() -> FontFamily {
    FontFamily::Name("icons".into())
}

/// Prepares fonts, colours and spacing.
pub fn set(ctx: &egui::Context) {
    ctx.set_fonts(fonts());
    ctx.all_styles_mut(|style| {
        let size = |size, family| FontId::new(size, family);
        style.text_styles = [
            (TextStyle::Small, size(12.5, FontFamily::Proportional)),
            (TextStyle::Body, size(14.5, FontFamily::Proportional)),
            (TextStyle::Button, size(13.5, medium())),
            (TextStyle::Heading, size(20.0, semibold())),
            (TextStyle::Monospace, size(12.5, FontFamily::Monospace)),
        ]
        .into();
        let spacing = &mut style.spacing;
        spacing.item_spacing = vec2(8.0, 6.0);
        spacing.button_padding = vec2(10.0, 5.0);
        spacing.interact_size.y = 26.0;
        spacing.icon_width = 16.0;
        spacing.icon_spacing = 8.0;
        spacing.menu_margin = Margin::same(6);
        spacing.window_margin = Margin::same(20);
        spacing.tooltip_width = 380.0;
        spacing.scroll = ScrollStyle {
            floating: true,
            bar_width: 9.0,
            floating_width: 4.0,
            floating_allocated_width: 0.0,
            foreground_color: true,
            dormant_handle_opacity: 0.0,
            active_handle_opacity: 0.35,
            interact_handle_opacity: 0.6,
            dormant_background_opacity: 0.0,
            active_background_opacity: 0.0,
            interact_background_opacity: 0.0,
            ..ScrollStyle::floating()
        };
        #[cfg(debug_assertions)]
        {
            style.debug.show_unaligned = false;
            style.debug.warn_if_rect_changes_id = false;
        }
    });
    for (theme, palette) in [(Theme::Dark, &DARK), (Theme::Light, &LIGHT)] {
        ctx.style_mut_of(theme, |style| paint(&mut style.visuals, palette));
    }
}

fn paint(visuals: &mut Visuals, palette: &Palette) {
    let dark = visuals.dark_mode;
    let look = |fill: Color32, line: Color32, text: Color32| WidgetVisuals {
        bg_fill: fill,
        weak_bg_fill: fill,
        bg_stroke: Stroke::new(1.0, line),
        fg_stroke: Stroke::new(1.0, text),
        corner_radius: CornerRadius::same(8),
        expansion: 0.0,
    };
    let widgets = &mut visuals.widgets;
    widgets.noninteractive = look(palette.base, palette.line, palette.text);
    widgets.inactive = look(palette.hover, palette.line, palette.soft);
    widgets.hovered = look(palette.hover, palette.weak, palette.text);
    widgets.active = look(palette.line, palette.accent, palette.text);
    widgets.open = look(palette.hover, palette.line, palette.text);
    visuals.weak_text_color = Some(palette.weak);
    visuals.hyperlink_color = palette.accent;
    visuals.selection.bg_fill = palette.select;
    visuals.selection.stroke = Stroke::new(1.0, palette.accent);
    visuals.text_cursor.stroke = Stroke::new(1.5, palette.accent);
    visuals.panel_fill = palette.base;
    visuals.window_fill = palette.raised;
    visuals.window_stroke = Stroke::new(1.0, palette.line);
    visuals.window_corner_radius = CornerRadius::same(16);
    visuals.menu_corner_radius = CornerRadius::same(12);
    visuals.extreme_bg_color = palette.quote;
    visuals.text_edit_bg_color = Some(palette.base);
    visuals.code_bg_color = palette.hover;
    visuals.faint_bg_color = palette.hover.gamma_multiply(0.5);
    visuals.warn_fg_color = palette.careful;
    visuals.error_fg_color = palette.bad;
    let shadow = |blur, y, alpha| Shadow {
        offset: [0, y],
        blur,
        spread: 0,
        color: Color32::from_black_alpha(if dark { alpha * 3 } else { alpha }),
    };
    visuals.popup_shadow = shadow(24, 8, 28);
    visuals.window_shadow = shadow(48, 16, 40);
}

/// Inter for texts, `JetBrains` Mono for code and Lucide for icons. What they do not have
/// comes from the fonts of egui, and then from a font of this computer.
fn fonts() -> FontDefinitions {
    let mut fonts = FontDefinitions::default();
    let mut add = |name: &str, data: &'static [u8], weight: f32| {
        let tweak = FontTweak {
            coords: VariationCoords::new([(b"wght", weight)]),
            ..FontTweak::default()
        };
        let data = FontData::from_static(data).tweak(tweak);
        fonts.font_data.insert(name.into(), Arc::new(data));
    };
    add("regular", INTER, 420.0);
    add("medium", INTER, 520.0);
    add("semibold", INTER, 620.0);
    add("mono", MONO, 420.0);
    add("icons", ICONS, 400.0);
    let others = fonts.families[&FontFamily::Proportional].clone();
    for (family, name) in [
        (FontFamily::Proportional, "regular"),
        (medium(), "medium"),
        (semibold(), "semibold"),
        (icons(), "icons"),
    ] {
        let mut names = vec![name.to_owned()];
        names.extend(others.iter().cloned());
        fonts.families.insert(family, names);
    }
    let mono = fonts.families.entry(FontFamily::Monospace).or_default();
    mono.insert(0, "mono".into());
    if let Some(font) = system_font() {
        let data = Arc::new(FontData::from_owned(font));
        fonts.font_data.insert("system".into(), data);
        for family in fonts.families.values_mut() {
            family.push("system".into());
        }
    }
    fonts
}

/// A font of this computer for scripts that the built-in fonts do not have.
fn system_font() -> Option<Vec<u8>> {
    const FONTS: [&str; 8] = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\malgun.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    ];
    FONTS.iter().find_map(|path| std::fs::read(path).ok())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_answer_looks_good() {
        for (state, statements, tone) in [
            (JobState::Completed, Some(2), Tone::Good),
            (JobState::Completed, Some(0), Tone::Careful),
            (JobState::Completed, None, Tone::Careful),
            (JobState::Running, Some(2), Tone::Busy),
            (JobState::Queued, None, Tone::Busy),
            (JobState::Failed, Some(2), Tone::Bad),
            (JobState::Interrupted, None, Tone::Bad),
            (JobState::Cancelled, None, Tone::Bad),
        ] {
            assert_eq!(tone_of(state, statements), tone, "{state:?} {statements:?}");
        }
    }

    /// The contrast of WCAG, from 1 to 21.
    fn contrast(one: Color32, other: Color32) -> f32 {
        let light = |colour: Color32| {
            let [r, g, b, _] = egui::Rgba::from(colour).to_array();
            0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05
        };
        let (one, other) = (light(one), light(other));
        one.max(other) / one.min(other)
    }

    #[test]
    fn every_text_can_be_read() {
        for (theme, palette) in [("dark", &DARK), ("light", &LIGHT)] {
            let grounds = [
                palette.base,
                palette.side,
                palette.raised,
                palette.quote,
                palette.bubble,
                palette.hover,
            ];
            let texts = [
                ("text", palette.text),
                ("soft", palette.soft),
                ("weak", palette.weak),
                ("accent", palette.accent),
                ("good", palette.good),
                ("careful", palette.careful),
                ("bad", palette.bad),
                ("busy", palette.busy),
            ];
            for (name, text) in texts {
                for ground in grounds {
                    let contrast = contrast(text, ground);
                    assert!(contrast >= 4.5, "{theme} {name} on {ground:?}: {contrast}");
                }
            }
            let code = [
                palette.text,
                palette.comment,
                palette.string,
                palette.number,
                palette.keyword,
                palette.kind,
            ];
            for text in code {
                for ground in [palette.quote, palette.added, palette.removed] {
                    let contrast = contrast(text, ground);
                    assert!(
                        contrast >= 4.5,
                        "{theme} {text:?} on {ground:?}: {contrast}"
                    );
                }
            }
            assert!(
                contrast(palette.on_accent, palette.accent) >= 4.5,
                "{theme}"
            );
            assert!(contrast(palette.text, palette.select) >= 4.5, "{theme}");
        }
    }

    /// Not every computer has a font with everything.
    #[test]
    fn the_built_in_fonts_have_every_sign_of_the_window() {
        let ctx = egui::Context::default();
        set(&ctx);
        let _ = ctx.run_ui(egui::RawInput::default(), |_| {});
        let has = |family: FontFamily, sign: char| {
            let font = FontId::new(14.0, family);
            ctx.fonts_mut(|fonts| fonts.has_glyph(&font, sign))
        };
        for family in [FontFamily::Proportional, medium(), semibold()] {
            for sign in
                "\u{2026}\u{b7}\u{2022}\u{2013}\u{201c}\u{201d}\u{2192}\u{2191}\u{2193}".chars()
            {
                assert!(has(family.clone(), sign), "{sign} in {family:?}");
            }
        }
        for icon in crate::icons::ALL {
            assert!(has(icons(), *icon), "{:x}", u32::from(*icon));
        }
    }
}
