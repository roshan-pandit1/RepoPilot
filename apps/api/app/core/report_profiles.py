"""Immutable identities of the two local qualification artifacts. Neither enables execution."""

from typing import NamedTuple


class ReportProfile(NamedTuple):
    model: str
    manifest: str
    local_manifest: str
    weights: str
    size: int


STANDARD = ReportProfile(
    "qwen2.5-coder:7b",
    "dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364",
    "4aaba1ee422af93aad53ecbdfc8a159770cf254a9950b7a4304cf9ee3555ef31",
    "60e05f2100071479f596b964f89f510f057ce397ea22f2833a0cfe029bfc2463", 4683074048,
)
LIGHTWEIGHT = ReportProfile(
    "qwen2.5-coder:1.5b",
    "97fd77e1db82ce40a6047685997a082012e7bc777796eca154f368c86d81a526",
    "08ea04dd74c81b6c9f2a94a8b24a8c1a42465a70ede70e54d9ef14e87b6b8981",
    "cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046", 1117320768,
)


def profile_for(model: str) -> ReportProfile:
    for profile in (STANDARD, LIGHTWEIGHT):
        if model == profile.model:
            return profile
    raise ValueError("unrecognized local report model")
