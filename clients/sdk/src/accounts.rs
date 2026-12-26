//! Which sign-ins a person needs to link their accounts.

use jiff::Timestamp;

use crate::error::{Error, Kind, Result};
use crate::models::{Account, AccountSignIn};
use crate::text::{Text, clean_line};

/// Accounts that one sign-in links together.
#[derive(Clone, Debug, PartialEq)]
pub struct LinkGroup {
    pub sign_in: AccountSignIn,
    pub accounts: Vec<Text>,
}

/// What has to be done to link a set of accounts.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct LinkPlan {
    pub sign_ins: Vec<LinkGroup>,
    /// Accounts that need a credential the person types.
    pub typed: Vec<Account>,
}

/// How linking one account ended.
#[derive(Clone, Debug)]
pub struct Linked {
    pub account: Text,
    pub outcome: Result<()>,
}

impl Account {
    /// True when questions can use the account now.
    pub fn is_usable(&self) -> bool {
        let lasts = self.expires_at.is_none_or(|end| end > Timestamp::now());
        self.linked && (lasts || self.renewable)
    }
}

impl LinkPlan {
    /// Plans for the named accounts, or for every one that is missing. A named account
    /// is linked again even when it works.
    pub fn new(accounts: &[Account], names: &[String]) -> Result<Self> {
        let mut chosen = Vec::new();
        if names.is_empty() {
            chosen.extend(accounts.iter().filter(|account| !account.is_usable()));
        }
        for name in names {
            let account = accounts.iter().find(|account| account.name == **name);
            let account = account.ok_or_else(|| {
                Error::new(
                    Kind::NotFound,
                    "not_found",
                    format!("there is no account named \"{}\"", clean_line(name)),
                )
            })?;
            if !chosen.contains(&account) {
                chosen.push(account);
            }
        }
        let mut plan = Self::default();
        for account in chosen {
            let Some(sign_in) = &account.sign_in else {
                plan.typed.push(account.clone());
                continue;
            };
            let name = account.name.clone();
            match plan
                .sign_ins
                .iter_mut()
                .find(|group| group.sign_in == *sign_in)
            {
                Some(group) => group.accounts.push(name),
                None => plan.sign_ins.push(LinkGroup {
                    sign_in: sign_in.clone(),
                    accounts: vec![name],
                }),
            }
        }
        Ok(plan)
    }

    pub fn is_empty(&self) -> bool {
        self.sign_ins.is_empty() && self.typed.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn account(name: &str, linked: bool, scope: Option<&str>) -> Account {
        let sign_in = scope.map(|scope| {
            json!({
                "device_url": "https://a/device", "token_url": "https://a/token",
                "client_id": "c", "scope": scope,
            })
        });
        serde_json::from_value(json!({
            "name": name, "kind": "github", "purpose": "provider", "accepts": ["bearer"],
            "linked": linked, "sign_in": sign_in,
        }))
        .unwrap()
    }

    fn names(group: &LinkGroup) -> Vec<&str> {
        group.accounts.iter().map(Text::as_str).collect()
    }

    #[test]
    fn accounts_with_the_same_sign_in_share_it() {
        let accounts = [
            account("one", false, Some("a")),
            account("two", false, Some("b")),
            account("three", false, Some("a")),
            account("linked", true, Some("a")),
            account("typed", false, None),
        ];
        let plan = LinkPlan::new(&accounts, &[]).unwrap();
        assert_eq!(plan.sign_ins.len(), 2);
        assert_eq!(names(&plan.sign_ins[0]), ["one", "three"]);
        assert_eq!(names(&plan.sign_ins[1]), ["two"]);
        assert_eq!(plan.typed[0].name, "typed");
    }

    #[test]
    fn only_named_accounts_are_linked_and_unknown_names_are_refused() {
        let accounts = [
            account("one", false, Some("a")),
            account("two", true, Some("a")),
        ];
        let plan = LinkPlan::new(&accounts, &["two".into(), "two".into()]).unwrap();
        assert_eq!(names(&plan.sign_ins[0]), ["two"]);
        let error = LinkPlan::new(&accounts, &["three".into()]).unwrap_err();
        assert_eq!(error.kind, Kind::NotFound);
    }

    #[test]
    fn an_expired_account_is_missing_unless_the_server_can_renew_it() {
        let mut expired = account("one", true, None);
        expired.expires_at = Some("2020-01-01T00:00:00Z".parse().unwrap());
        assert_eq!(
            LinkPlan::new(&[expired.clone()], &[]).unwrap().typed.len(),
            1
        );
        expired.renewable = true;
        assert!(LinkPlan::new(&[expired], &[]).unwrap().is_empty());
    }
}
