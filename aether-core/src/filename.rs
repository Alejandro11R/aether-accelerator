use reqwest::header::{HeaderMap, CONTENT_DISPOSITION};

pub fn from_headers(headers: &HeaderMap) -> Option<String> {
    headers
        .get_all(CONTENT_DISPOSITION)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .find_map(content_disposition_filename)
}

pub fn from_url(url: &reqwest::Url) -> Option<String> {
    let last = url.path_segments()?.next_back()?;
    sanitize_filename(&String::from_utf8_lossy(&percent_decode(last, false)?))
}

fn content_disposition_filename(value: &str) -> Option<String> {
    let mut quoted = false;
    let mut escaped = false;
    let parameters = value.split(|ch| {
        if escaped {
            escaped = false;
        } else if quoted && ch == '\\' {
            escaped = true;
        } else if ch == '"' {
            quoted = !quoted;
        } else if ch == ';' && !quoted {
            return true;
        }
        false
    });

    let mut plain = None;
    for parameter in parameters.skip(1) {
        let Some((key, value)) = parameter.split_once('=') else {
            continue;
        };
        let value = value.trim();
        if key.trim().eq_ignore_ascii_case("filename*") {
            if let Some(name) = extended_filename(value) {
                return Some(name);
            }
        } else if key.trim().eq_ignore_ascii_case("filename") && plain.is_none() {
            plain = quoted_value(value)
                .and_then(|value| percent_decode(&value, false))
                .and_then(|decoded| sanitize_filename(&String::from_utf8_lossy(&decoded)));
        }
    }
    plain
}

fn quoted_value(value: &str) -> Option<String> {
    let Some(quoted) = value.strip_prefix('"') else {
        return Some(value.to_owned());
    };
    let mut chars = quoted.strip_suffix('"')?.chars();
    let mut unescaped = String::new();
    while let Some(ch) = chars.next() {
        unescaped.push(if ch == '\\' { chars.next()? } else { ch });
    }
    Some(unescaped)
}

fn extended_filename(value: &str) -> Option<String> {
    let (charset, rest) = value.split_once('\'')?;
    let (_, encoded) = rest.split_once('\'')?;
    if !charset.eq_ignore_ascii_case("UTF-8") {
        return None;
    }
    let decoded = percent_decode(encoded, true)?;
    sanitize_filename(std::str::from_utf8(&decoded).ok()?)
}

fn percent_decode(value: &str, strict: bool) -> Option<Vec<u8>> {
    let mut decoded = Vec::with_capacity(value.len());
    let mut bytes = value.bytes();
    while let Some(byte) = bytes.next() {
        if byte == b'%' {
            let mut digits = bytes.clone();
            let high = digits
                .next()
                .and_then(|digit| char::from(digit).to_digit(16));
            let low = digits
                .next()
                .and_then(|digit| char::from(digit).to_digit(16));
            if let (Some(high), Some(low)) = (high, low) {
                decoded.push((high * 16 + low) as u8);
                bytes = digits;
                continue;
            }
            if strict {
                return None;
            }
        }
        decoded.push(byte);
    }
    Some(decoded)
}

fn sanitize_filename(value: &str) -> Option<String> {
    let cleaned: String = value
        .chars()
        .filter(|ch| !matches!(ch, '/' | '\\'))
        .map(|ch| {
            if ch.is_control() || matches!(ch, '*' | '?' | ':' | '"' | '<' | '>' | '|') {
                '_'
            } else {
                ch
            }
        })
        .collect();
    let trimmed = cleaned.trim_matches(|ch: char| ch == '.' || ch.is_whitespace());
    if trimmed.is_empty() {
        return None;
    }
    let stem = trimmed.split('.').next()?.trim_end().to_ascii_uppercase();
    let device = matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || stem
        .strip_prefix("COM")
        .or_else(|| stem.strip_prefix("LPT"))
        .is_some_and(|number| {
            matches!(
                number,
                "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
            )
        });
    Some(if device {
        format!("_{trimmed}")
    } else {
        trimmed.to_owned()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitizes_path_separators_control_and_windows_punctuation() {
        assert_eq!(
            sanitize_filename(" .. /\\report:*?\"<>|\u{0000}\u{007f}.zip. ").as_deref(),
            Some("report_________.zip")
        );
        assert_eq!(sanitize_filename(" . /\\ . "), None);
    }

    #[test]
    fn protects_windows_device_names_even_with_extensions() {
        for name in [
            "CON", "prn", "Aux", "nUL", "conin$", "CONOUT$", "CoM¹", "LPT³",
        ] {
            let input = format!("{name} .tar.gz");
            assert_eq!(sanitize_filename(&input), Some(format!("_{input}")));
        }
        for number in 1..=9 {
            for prefix in ["COM", "lpt"] {
                let input = format!("{prefix}{number}.txt");
                assert_eq!(sanitize_filename(&input), Some(format!("_{input}")));
            }
        }
        for name in ["COM0", "COM10.txt", "nully.bin", "normal"] {
            assert_eq!(sanitize_filename(name).as_deref(), Some(name));
        }
    }

    #[test]
    fn prefers_utf8_extended_name_in_either_order() {
        for value in [
            "attachment; filename=\"fallback.txt\"; FILENAME*=UTF-8''caf%C3%A9.txt",
            "inline; filename*=utf-8'es'caf%C3%A9.txt; filename=fallback.txt",
        ] {
            assert_eq!(
                content_disposition_filename(value).as_deref(),
                Some("café.txt")
            );
        }
    }

    #[test]
    fn parses_quoted_names_and_falls_back_from_invalid_extended_values() {
        for extended in [
            "UTF-8''%FF",
            "UTF-8''bad%XZ",
            "ISO-8859-1''other",
            "UTF-8''...",
        ] {
            let value = format!(
                "attachment; other=\"ignored; filename=wrong\"; filename*={extended}; filename=\"a;b\\\"c%20d.txt\""
            );
            assert_eq!(
                content_disposition_filename(&value).as_deref(),
                Some("a;b_c d.txt")
            );
        }
        assert_eq!(
            content_disposition_filename("attachment; filename=\"...\""),
            None
        );
    }

    #[test]
    fn percent_decodes_url_segment_once_before_sanitizing() {
        let url = reqwest::Url::parse("https://example.test/%2F..%5CCON.txt%20?ignored").unwrap();
        assert_eq!(from_url(&url).as_deref(), Some("_CON.txt"));

        let url = reqwest::Url::parse("https://example.test/a%252Fb%ZZ%FF.txt").unwrap();
        assert_eq!(from_url(&url).as_deref(), Some("a%2Fb%ZZ�.txt"));

        let url = reqwest::Url::parse("https://example.test/").unwrap();
        assert_eq!(from_url(&url), None);
    }
}
