//! One rule identity per proof, including isolated operation previews.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Rules {
    V01,
    V02,
    V03,
    V04,
    V05,
    V06,
    #[default]
    V08,
    V10,
}

impl Rules {
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "v0.1" => Some(Self::V01),
            "v0.2" => Some(Self::V02),
            "v0.3" => Some(Self::V03),
            "v0.4" => Some(Self::V04),
            "v0.5" => Some(Self::V05),
            "v0.6" => Some(Self::V06),
            "v0.8" => Some(Self::V08),
            "v1.0" => Some(Self::V10),
            _ => None,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::V01 => "v0.1",
            Self::V02 => "v0.2",
            Self::V03 => "v0.3",
            Self::V04 => "v0.4",
            Self::V05 => "v0.5",
            Self::V06 => "v0.6",
            Self::V08 => "v0.8",
            Self::V10 => "v1.0",
        }
    }
    // Resource advice and entry bindings are available from v0.2 onward.
    pub fn supports_v2(self) -> bool {
        !matches!(self, Self::V01)
    }

    pub fn supports_v3(self) -> bool {
        matches!(self, Self::V03) || self.supports_v4()
    }

    pub fn supports_v4(self) -> bool {
        matches!(self, Self::V04) || self.supports_v5()
    }

    /// Shared syntax and capabilities only. Evidence keys must use the exact name.
    pub fn supports_v5(self) -> bool {
        self == Self::V05 || self.supports_v6()
    }

    pub fn supports_v6(self) -> bool {
        self == Self::V06 || self.supports_v8()
    }
    pub fn supports_v8(self) -> bool {
        matches!(self, Self::V08 | Self::V10)
    }
    // Every admitted bare target is little-endian with 64-bit pointers.
    // Never infer another target's layout from the host running the checker.
    pub(super) fn bare_pointer_bytes(self, target: &str) -> Option<i128> {
        self.bare_target(target).then_some(8)
    }

    pub fn bare_target(self, name: &str) -> bool {
        (self.supports_v8() && matches!(name, "aarch64-unknown-none" | "x86_64-unknown-none"))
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
            assert_eq!(Rules::V06.bare_pointer_bytes(name), None);
        }
        assert_eq!(Rules::V10.bare_pointer_bytes("thumbv7em-none-eabi"), None);
    }
    #[test]
    fn stable_default_and_explicit_versions() {
        assert_eq!(Rules::default(), Rules::V08);
        for version in [
            Rules::V01,
            Rules::V02,
            Rules::V03,
            Rules::V04,
            Rules::V05,
            Rules::V06,
            Rules::V08,
            Rules::V10,
        ] {
            assert_eq!(Rules::parse(version.name()), Some(version));
        }
        assert_eq!(Rules::parse("latest"), None);
        assert_eq!(Rules::parse("v0.7"), None);
        assert_eq!(Rules::parse("v0.9"), None);
        assert!(Rules::V10.supports_v6());
        assert!(!Rules::default().bare_target("aarch64-unknown-none-softfloat"));
        assert!(Rules::V10.bare_target("aarch64-unknown-none-softfloat"));
        assert_ne!(Rules::V05.name(), Rules::V06.name());
        for rules in [Rules::V05, Rules::V06, Rules::V08] {
            assert!(
                rules.supports_v2()
                    && rules.supports_v3()
                    && rules.supports_v4()
                    && rules.supports_v5()
            );
        }
        assert!(!Rules::V04.supports_v5());
        assert!(!Rules::V03.supports_v4());
    }
}
