//! One rule identity per proof, including isolated operation previews.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Rules {
    V01,
    V02,
    V03,
    #[default]
    V04,
    V05,
}

impl Rules {
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "v0.1" => Some(Self::V01),
            "v0.2" => Some(Self::V02),
            "v0.3" => Some(Self::V03),
            "v0.4" => Some(Self::V04),
            "v0.5" => Some(Self::V05),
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
        matches!(self, Self::V04 | Self::V05)
    }
}

#[cfg(test)]
mod tests {
    use super::Rules;
    #[test]
    fn stable_default_and_explicit_versions() {
        assert_eq!(Rules::default(), Rules::V04);
        for version in [Rules::V01, Rules::V02, Rules::V03, Rules::V04, Rules::V05] {
            assert_eq!(Rules::parse(version.name()), Some(version));
        }
        assert_eq!(Rules::parse("latest"), None);
        assert_eq!(Rules::parse("v0.6"), None);
        assert!(Rules::V05.supports_v2() && Rules::V05.supports_v3() && Rules::V05.supports_v4());
        assert!(!Rules::V03.supports_v4());
    }
}
