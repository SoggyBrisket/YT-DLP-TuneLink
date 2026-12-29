"""Copies core's tests that need no PC into build/core-tests, adjusted for Android's JUnit 4."""

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS = HERE.parent / "core/src/test/kotlin/tunelink"
OUT = HERE / "build/core-tests"
RULE = (
    "@get:org.junit.Rule val temporary = org.junit.rules.TemporaryFolder()\n"
    "    private val folder: java.io.File get() = temporary.root\n"
)

for name in ("core/StoreTest", "core/ScoreTest", "core/LyricsTest", "link/NoiseTest", "wifi/WifiDoorTest"):
    text = (TESTS / f"{name}.kt").read_text(encoding="utf-8")
    text = text.replace("import org.junit.jupiter.api.io.TempDir\n", "")
    text = text.replace("@TempDir lateinit var folder: File\n", RULE)
    if "(@TempDir folder: File)" in text:
        text = text.replace("(@TempDir folder: File)", "()")
        text = re.sub(r"(\nclass \w+ \{\n)", lambda m: m[1] + "    " + RULE, text, count=1)
    # The newest changes are in a second file while the database is open.
    text = text.replace(".copyTo(", ".copyDatabaseTo(")
    if ".copyDatabaseTo(" in text:
        text = text.replace("import tunelink.TestDatabase\n", "import tunelink.TestDatabase\nimport tunelink.copyDatabaseTo\n")
    text = text.replace("import org.junit.jupiter.params.ParameterizedTest\n", "import org.junit.jupiter.api.Test\n")
    text = text.replace("import org.junit.jupiter.params.provider.MethodSource\n", "")
    text = re.sub(
        r'@ParameterizedTest\n    @MethodSource\("(\w+)"\)\n    fun (`[^`]+`)\(',
        r"@Test\n    fun \2() = \1().forEach(::verify)\n\n    private fun verify(",
        text,
    )
    # Android 8 allows only simple names.
    text = re.sub(r"fun `([^`]+)`", lambda m: "fun " + re.sub(r"\W+", "_", m[1]), text)
    assert "TempDir" not in text and "Parameterized" not in text, name
    target = OUT / f"{name}.kt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
