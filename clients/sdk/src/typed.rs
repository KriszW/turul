//! What people type about time, lines and columns, as the server takes it.

use jiff::civil::Date;
use jiff::{SignedDuration, Timestamp};

use crate::error::{Error, Result};
use crate::models::Operator;
use crate::requests::NewCondition;

/// A time as the server takes it. `2h` is two hours ago.
pub fn moment(text: &str) -> Result<String> {
    let wrong =
        || Error::invalid("write a time such as 2026-01-31, 2026-01-31T09:30:00Z, 2h or 3d");
    let sent = |time: Timestamp| time.strftime("%Y-%m-%dT%H:%M:%SZ").to_string();
    if text.len() == 10 && text.parse::<Date>().is_ok() {
        return Ok(text.to_owned());
    }
    if let Ok(time) = text.parse::<Timestamp>() {
        return Ok(sent(time));
    }
    let digits = text.trim_end_matches(|c: char| !c.is_ascii_digit());
    let hours = match &text[digits.len()..] {
        "m" => None,
        "h" => Some(1),
        "d" => Some(24),
        "w" => Some(7 * 24),
        _ => return Err(wrong()),
    };
    let number: i64 = digits.parse::<u32>().map_err(|_| wrong())?.into();
    let ago = hours.map_or_else(
        || SignedDuration::from_mins(number),
        |hours| SignedDuration::from_hours(number * hours),
    );
    let time = Timestamp::now().checked_sub(ago).map_err(|_| wrong())?;
    Ok(sent(time))
}

/// `10-40`, or `10` for a single line.
pub fn lines(text: &str) -> Result<(u64, u64)> {
    let (first, last) = text.split_once('-').unwrap_or((text, text));
    match (first.parse(), last.parse()) {
        (Ok(first), Ok(last)) if 0 < first && first <= last => Ok((first, last)),
        _ => Err(Error::invalid("write lines such as 10-40")),
    }
}

/// `Status=500`, `Status!=500`, `Message~timeout`, `DurationMs>1000` or `DurationMs<10`.
pub fn condition(text: &str) -> Result<NewCondition> {
    let wrong = || {
        Error::invalid(
            "write a condition such as Status=500, Status!=500, Message~text, Ms>10 or Ms<10",
        )
    };
    let at = text.find(['=', '!', '~', '>', '<']).ok_or_else(wrong)?;
    let (field, rest) = text.split_at(at);
    let (op, value) = if let Some(value) = rest.strip_prefix("!=") {
        (Operator::Not, value)
    } else {
        let op = match &rest[..1] {
            "=" => Operator::Is,
            "~" => Operator::Has,
            ">" => Operator::Over,
            "<" => Operator::Under,
            _ => return Err(wrong()),
        };
        (op, &rest[1..])
    };
    // There is no "at least", and ">=10" would silently compare with the text "=10".
    if field.trim().is_empty() || value.starts_with('=') {
        return Err(wrong());
    }
    Ok(NewCondition {
        field: field.trim().into(),
        op,
        value: value.trim().into(),
    })
}

/// Several conditions with `;` between them.
pub fn conditions(text: &str) -> Result<Vec<NewCondition>> {
    let parts = text.split(';').filter(|part| !part.trim().is_empty());
    parts.map(condition).collect()
}

/// Several names with `;` or `,` between them. They can have spaces.
pub fn names(text: &str) -> Vec<String> {
    let parts = text.split([';', ',']).map(str::trim);
    parts
        .filter(|part| !part.is_empty())
        .map(str::to_owned)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times_can_be_written_as_how_long_ago() {
        for (written, sent) in [
            ("2026-01-31", "2026-01-31"),
            ("2026-01-31T09:30:00Z", "2026-01-31T09:30:00Z"),
            ("2026-01-31T09:30:00+01:00", "2026-01-31T08:30:00Z"),
        ] {
            assert_eq!(moment(written).unwrap(), sent);
        }
        for (written, minutes) in [("90m", 90), ("2h", 120), ("3d", 4320), ("1w", 10080)] {
            let time: Timestamp = moment(written).unwrap().parse().unwrap();
            let ago = Timestamp::now().duration_since(time).as_secs() - minutes * 60;
            assert!((0..60).contains(&ago), "{written}: {ago}");
        }
        for wrong in [
            "",
            "yesterday",
            "h",
            "-1h",
            "1.5h",
            "2026-02-30",
            "2026-01-31T09:30:00",
            "3é",
            "4294967295w",
        ] {
            assert!(moment(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn conditions_and_lines_are_read_as_they_are_written() {
        for (written, field, op, value) in [
            ("Status=500", "Status", Operator::Is, "500"),
            ("Status!=500", "Status", Operator::Not, "500"),
            ("Message~a = b", "Message", Operator::Has, "a = b"),
            ("Duration ms > 10", "Duration ms", Operator::Over, "10"),
            ("Ms<-1.5", "Ms", Operator::Under, "-1.5"),
            ("Caller=", "Caller", Operator::Is, ""),
        ] {
            let condition = condition(written).unwrap();
            assert_eq!(
                (&*condition.field, condition.op, &*condition.value),
                (field, op, value)
            );
        }
        for wrong in [
            "", "Status", "=500", " =500", "Ms>=10", "Ms<=10", "a!b", "a==b",
        ] {
            assert!(condition(wrong).is_err(), "{wrong}");
        }
        assert_eq!(lines("10-40").unwrap(), (10, 40));
        assert_eq!(lines("7").unwrap(), (7, 7));
        for wrong in ["", "0", "0-3", "9-3", "3-", "-3", "a-b", "1-2-3"] {
            assert!(lines(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn several_things_can_be_in_one_field() {
        let read = conditions(" Status=500; ;Message~a, b ").unwrap();
        assert_eq!(read.len(), 2);
        assert_eq!((&*read[1].field, &*read[1].value), ("Message", "a, b"));
        assert_eq!(conditions(" ").unwrap(), []);
        assert!(conditions("Status=500; Message").is_err());
        assert_eq!(
            names("Status; Duration ms,,Caller "),
            ["Status", "Duration ms", "Caller"]
        );
        assert!(names(" , ").is_empty());
    }
}
