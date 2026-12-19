//! One rule identity per proof, including isolated operation previews.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Rules {
    V01,
    V02,
    #[default]
    V03,
    V04,
}

impl Rules {
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "v0.1" => Some(Self::V01),
            "v0.2" => Some(Self::V02),
            "v0.3" => Some(Self::V03),
            "v0.4" => Some(Self::V04),
            _ => None,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::V01 => "v0.1",
            Self::V02 => "v0.2",
            Self::V03 => "v0.3",
            Self::V04 => "v0.4",
        }
    }
    // Resource advice and entry bindings are available from v0.2 onward.
    pub fn supports_v2(self) -> bool {
        matches!(self, Self::V02 | Self::V03 | Self::V04)
    }

    pub fn supports_v3(self) -> bool {
        matches!(self, Self::V03 | Self::V04)
    }
}

#[cfg(test)]
mod tests {
    use super::Rules;
    #[test]
    fn stable_default_and_explicit_versions() {
        assert_eq!(Rules::default(), Rules::V03);
        for version in [Rules::V01, Rules::V02, Rules::V03, Rules::V04] {
            assert_eq!(Rules::parse(version.name()), Some(version));
        }
        assert_eq!(Rules::parse("latest"), None);
    }
}
