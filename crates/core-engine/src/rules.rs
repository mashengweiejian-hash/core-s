//! One rule identity per proof, including isolated operation previews.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Rules {
    V08,
    #[default]
    V10,
}

impl Rules {
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "v0.8" => Some(Self::V08),
            "v1.0" => Some(Self::V10),
            _ => None,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::V08 => "v0.8",
            Self::V10 => "v1.0",
        }
    }
    // Every admitted bare target is little-endian with 64-bit pointers.
    // Never infer another target's layout from the host running the checker.
    pub(super) fn bare_pointer_bytes(self, target: &str) -> Option<i128> {
        self.bare_target(target).then_some(8)
    }

    pub fn bare_target(self, name: &str) -> bool {
        matches!(name, "aarch64-unknown-none" | "x86_64-unknown-none")
            || (self == Self::V10 && name == "aarch64-unknown-none-softfloat")
    }
}

#[cfg(test)]
mod tests {
    use super::Rules;
    #[test]
    fn bare_pointer_width_follows_the_selected_rule() {
        for name in [
            "aarch64-unknown-none",
            "x86_64-unknown-none",
            "aarch64-unknown-none-softfloat",
        ] {
            assert_eq!(Rules::V10.bare_pointer_bytes(name), Some(8));
            assert_eq!(
                Rules::V08.bare_pointer_bytes(name),
                if name.ends_with("-softfloat") {
                    None
                } else {
                    Some(8)
                }
            );
        }
        assert_eq!(Rules::V10.bare_pointer_bytes("thumbv7em-none-eabi"), None);
    }
    #[test]
    fn stable_default_and_explicit_versions() {
        assert_eq!(Rules::default(), Rules::V10);
        for version in [Rules::V08, Rules::V10] {
            assert_eq!(Rules::parse(version.name()), Some(version));
        }
        assert_eq!(Rules::parse("latest"), None);
        assert_eq!(Rules::parse("v0.7"), None);
        assert_eq!(Rules::parse("v0.9"), None);
        for value in [
            "v0.1", "v0.2", "v0.3", "v0.4", "v0.5", "v0.6", "v0.7", "v0.9", "", "v1.1", "latest",
        ] {
            assert_eq!(Rules::parse(value), None);
        }
        assert!(!Rules::V08.bare_target("aarch64-unknown-none-softfloat"));
        assert!(Rules::default().bare_target("aarch64-unknown-none-softfloat"));
    }
}
