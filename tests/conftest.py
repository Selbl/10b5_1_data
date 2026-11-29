import io
import zipfile
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures() -> Path:
    return FIX


def _tsv(rows: list[list[str]]) -> str:
    return "\n".join("\t".join(r) for r in rows) + "\n"


@pytest.fixture
def insider_zip() -> bytes:
    """A small 2024q2_form345.zip in the SEC Insider Transactions Data Sets layout."""
    sub = _tsv(
        [
            [
                "ACCESSION_NUMBER",
                "FILING_DATE",
                "PERIOD_OF_REPORT",
                "DOCUMENT_TYPE",
                "ISSUERCIK",
                "ISSUERNAME",
                "ISSUERTRADINGSYMBOL",
                "AFF10B5ONE",
            ],
            [
                "0001000001-24-000015",
                "10-MAY-2024",
                "08-MAY-2024",
                "4",
                "1000001",
                "Acme Widgets Inc",
                "ACMW",
                "1",
            ],
            [
                "0001000002-24-000020",
                "15-MAY-2024",
                "13-MAY-2024",
                "4",
                "1000002",
                "Beta Therapeutics",
                "BETA",
                "0",
            ],
            [
                "0001000002-24-000021",
                "16-MAY-2024",
                "16-MAY-2024",
                "3",
                "1000002",
                "Beta Therapeutics",
                "BETA",
                "",
            ],
        ]
    )
    own = _tsv(
        [
            ["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME", "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE"],
            ["0001000001-24-000015", "2000001", "Doe Jane Q", "Officer", "Chief Financial Officer"],
            ["0001000002-24-000020", "2000002", "Smithee Alan", "Officer", "Chief Medical Officer"],
        ]
    )
    nd = _tsv(
        [
            [
                "ACCESSION_NUMBER",
                "NONDERIV_TRANS_SK",
                "SECURITY_TITLE",
                "TRANS_DATE",
                "TRANS_CODE",
                "TRANS_CODE_FN",
                "TRANS_SHARES",
                "TRANS_PRICEPERSHARE",
                "TRANS_PRICEPERSHARE_FN",
                "TRANS_ACQUIRED_DISP_CD",
                "SHRS_OWND_FOLWNG_TRANS",
                "DIRECT_INDIRECT_OWNERSHIP",
            ],
            [
                "0001000001-24-000015",
                "101",
                "Common Stock",
                "08-MAY-2024",
                "S",
                "F1",
                "5000",
                "42.17",
                "F2",
                "D",
                "120500",
                "D",
            ],
            [
                "0001000002-24-000020",
                "102",
                "Common Stock",
                "13-MAY-2024",
                "S",
                "F1",
                "2500",
                "7.5",
                "",
                "D",
                "80000",
                "D",
            ],
        ]
    )
    fn = _tsv(
        [
            ["ACCESSION_NUMBER", "FOOTNOTE_ID", "FOOTNOTE_TXT"],
            [
                "0001000001-24-000015",
                "F1",
                "Effected pursuant to a Rule 10b5-1 trading plan adopted on February 14, 2024.",
            ],
            ["0001000001-24-000015", "F2", "Weighted average price."],
            ["0001000002-24-000020", "F1", "Shares sold to cover tax withholding on vesting of RSUs."],
        ]
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SUBMISSION.tsv", sub)
        z.writestr("REPORTINGOWNER.tsv", own)
        z.writestr("NONDERIV_TRANS.tsv", nd)
        z.writestr("FOOTNOTES.tsv", fn)
        z.writestr("FORM_345_metadata.json", "{}")
    return buf.getvalue()
