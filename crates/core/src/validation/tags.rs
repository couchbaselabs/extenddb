// Copyright 2026 ExtendDB contributors
// SPDX-License-Identifier: Apache-2.0

//! Validation of resource tags (`TagResource`, `UntagResource`, `CreateTable.Tags`).
//!
//! `DynamoDB`'s rules:
//! - the API's `Tag` shape: a key is 1–128 characters, a value 0–256;
//! - "Tagging restrictions in `DynamoDB`": keys and values are letters, digits,
//!   white space and `_ . : / = + - @`; the `aws:` prefix is reserved for AWS;
//!   a resource holds at most 50 tags.
//!
//! Lengths count Unicode characters, not bytes.

use crate::error::DynamoDbError;
use crate::types::Tag;

/// Most tags one resource may hold.
pub const MAX_TAGS_PER_RESOURCE: usize = 50;

const MAX_KEY_CHARS: usize = 128;
const MAX_VALUE_CHARS: usize = 256;

fn tag_char(c: char) -> bool {
    c.is_alphanumeric() || c.is_whitespace() || "_.:/=+-@".contains(c)
}

fn length_error(value: &str, at: &str, constraint: &str) -> DynamoDbError {
    DynamoDbError::ValidationException(format!(
        "1 validation error detected: Value '{value}' at '{at}' failed to satisfy constraint: \
         Member must have length {constraint}"
    ))
}

/// Validate one tag key: its length, the reserved prefix and its characters.
/// `at` names it in a length error, as `DynamoDB` does (`tags.1.member.key`).
fn validate_tag_key(key: &str, at: &str) -> Result<(), DynamoDbError> {
    let n = key.chars().count();
    if n == 0 {
        return Err(length_error(key, at, "greater than or equal to 1"));
    }
    if n > MAX_KEY_CHARS {
        return Err(length_error(key, at, "less than or equal to 128"));
    }
    if key.starts_with("aws:") {
        return Err(DynamoDbError::ValidationException(format!(
            "One or more parameter values were invalid: tag key '{key}' uses the 'aws:' prefix, \
             which is reserved for AWS"
        )));
    }
    if !key.chars().all(tag_char) {
        return Err(DynamoDbError::ValidationException(format!(
            "One or more parameter values were invalid: tag key '{key}' may contain only letters, \
             digits, white space and _ . : / = + - @"
        )));
    }
    Ok(())
}

/// Validate the tags of one request: each key and value, then that the
/// resource would hold at most [`MAX_TAGS_PER_RESOURCE`] tags. `existing` is
/// the keys the resource holds now (none for `CreateTable`); a key already
/// there is overwritten and adds no tag.
///
/// # Errors
///
/// `ValidationException` naming the first tag that breaks a rule, or the limit.
pub fn validate_tags<'a>(
    tags: &[Tag],
    existing: impl IntoIterator<Item = &'a str>,
) -> Result<(), DynamoDbError> {
    for (i, tag) in tags.iter().enumerate() {
        let n = i + 1;
        validate_tag_key(&tag.key, &format!("tags.{n}.member.key"))?;
        if tag.value.chars().count() > MAX_VALUE_CHARS {
            return Err(length_error(
                &tag.value,
                &format!("tags.{n}.member.value"),
                "less than or equal to 256",
            ));
        }
        if !tag.value.chars().all(tag_char) {
            return Err(DynamoDbError::ValidationException(format!(
                "One or more parameter values were invalid: the value of tag key '{}' may contain \
                 only letters, digits, white space and _ . : / = + - @",
                tag.key
            )));
        }
    }
    let mut keys: std::collections::BTreeSet<&str> = existing.into_iter().collect();
    keys.extend(tags.iter().map(|t| t.key.as_str()));
    if keys.len() > MAX_TAGS_PER_RESOURCE {
        return Err(DynamoDbError::ValidationException(format!(
            "One or more parameter values were invalid: a resource can hold at most \
             {MAX_TAGS_PER_RESOURCE} tags; this request would leave {}",
            keys.len()
        )));
    }
    Ok(())
}

/// Validate the tags of a `TagResource`: at least one (`DynamoDB`'s message),
/// then [`validate_tags`].
///
/// # Errors
///
/// `ValidationException`.
pub fn validate_tag_resource<'a>(
    tags: &[Tag],
    existing: impl IntoIterator<Item = &'a str>,
) -> Result<(), DynamoDbError> {
    if tags.is_empty() {
        return Err(DynamoDbError::ValidationException(
            "Atleast one Tag needs to be provided as Input.".to_owned(),
        ));
    }
    validate_tags(tags, existing)
}

/// Validate the keys of an `UntagResource`: at least one (`DynamoDB`'s
/// message), each 1–128 characters.
///
/// # Errors
///
/// `ValidationException`.
pub fn validate_untag_resource(keys: &[String]) -> Result<(), DynamoDbError> {
    if keys.is_empty() {
        return Err(DynamoDbError::ValidationException(
            "Atleast one Tag Key needs to be provided as Input.".to_owned(),
        ));
    }
    for (i, key) in keys.iter().enumerate() {
        let n = key.chars().count();
        let at = format!("tagKeys.{}.member", i + 1);
        if n == 0 {
            return Err(length_error(key, &at, "greater than or equal to 1"));
        }
        if n > MAX_KEY_CHARS {
            return Err(length_error(key, &at, "less than or equal to 128"));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tag(k: &str, v: &str) -> Tag {
        Tag {
            key: k.to_owned(),
            value: v.to_owned(),
        }
    }

    fn refused(r: Result<(), DynamoDbError>) -> String {
        match r {
            Err(DynamoDbError::ValidationException(m)) => m,
            other => panic!("expected ValidationException, got {other:?}"),
        }
    }

    #[test]
    fn valid_tags_pass() {
        let tags = [
            tag("env", ""),
            tag("Cost Center", "a.b_c:d/e=f+g-h@i"),
            tag("ünï", "é x"),
            tag(&"k".repeat(128), &"v".repeat(256)),
        ];
        assert!(validate_tag_resource(&tags, []).is_ok());
    }

    #[test]
    fn empty_lists_get_dynamodbs_messages() {
        assert_eq!(
            refused(validate_tag_resource(&[], [])),
            "Atleast one Tag needs to be provided as Input."
        );
        assert_eq!(
            refused(validate_untag_resource(&[])),
            "Atleast one Tag Key needs to be provided as Input."
        );
    }

    #[test]
    fn lengths_count_characters() {
        let m = refused(validate_tag_resource(
            &[tag("ok", "v"), tag(&"k".repeat(129), "v")],
            [],
        ));
        assert!(
            m.contains("at 'tags.2.member.key'") && m.contains("less than or equal to 128"),
            "{m}"
        );
        let m = refused(validate_tag_resource(&[tag("", "v")], []));
        assert!(m.contains("greater than or equal to 1"), "{m}");
        let m = refused(validate_tag_resource(&[tag("k", &"v".repeat(257))], []));
        assert!(m.contains("at 'tags.1.member.value'"), "{m}");
        // 128 two-byte characters is 128 characters.
        assert!(validate_tag_resource(&[tag(&"é".repeat(128), "v")], []).is_ok());
        let m = refused(validate_untag_resource(&["k".repeat(129)]));
        assert!(m.contains("at 'tagKeys.1.member'"), "{m}");
    }

    #[test]
    fn reserved_prefix_and_characters_are_refused() {
        assert!(refused(validate_tag_resource(&[tag("aws:owner", "v")], [])).contains("aws:"));
        assert!(refused(validate_tag_resource(&[tag("a*b", "v")], [])).contains("tag key 'a*b'"));
        assert!(
            refused(validate_tag_resource(&[tag("k", "x#y")], [])).contains("value of tag key 'k'")
        );
        // `aws` without the colon is an ordinary key.
        assert!(validate_tag_resource(&[tag("aws", "v")], []).is_ok());
    }

    #[test]
    fn at_most_fifty_tags_counting_overwrites_once() {
        let have: Vec<String> = (0..50).map(|i| format!("k{i}")).collect();
        let have = have.iter().map(String::as_str);
        assert!(validate_tag_resource(&[tag("k0", "new")], have.clone()).is_ok());
        let m = refused(validate_tag_resource(&[tag("k50", "v")], have));
        assert!(
            m.contains("at most 50 tags") && m.contains("would leave 51"),
            "{m}"
        );
        let many: Vec<Tag> = (0..51).map(|i| tag(&format!("t{i}"), "v")).collect();
        assert!(validate_tags(&many, []).is_err());
    }
}
