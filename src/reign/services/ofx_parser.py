"""OFX/QFX bank statement parser (ofxparse wrapper → internal row shape)."""

import hashlib
import json
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO

from ofxparse import OfxParser

from reign.exceptions import CSVParseError

logger = logging.getLogger("reign.ofx_parser")
CURRENCY_CODE_LEN = 3


def parse_ofx(content: bytes) -> tuple[str, list[dict]]:
    """Parse OFX/QFX bytes, return (\"ofx\", transactions).

    Rows have the CSV fields plus a nullable external_id derived from the statement's FITID.
    Raises CSVParseError (mapped to 422 downstream) on invalid payloads.
    """
    try:
        ofx = OfxParser.parse(BytesIO(content))
    except Exception as e:
        raise CSVParseError(f"Invalid OFX/QFX file: {e}") from e
    if len(ofx.accounts) > 1:
        raise CSVParseError(
            "This OFX/QFX file contains multiple accounts. Export a separate file for each account."
        )
    try:
        account = ofx.account
        statement = account.statement
        # ofxparse maps CURDEF to Statement.currency and, for bank/card files, Account.curdef.
        currency = (
            (
                getattr(statement, "currency", None)
                or getattr(account, "curdef", None)
                or getattr(account, "currency", None)
                or "IDR"
            )
            .strip()
            .upper()
        )
        raw = statement.transactions
    except Exception as e:
        raise CSVParseError(f"OFX/QFX has no statement transactions: {e}") from e

    # A FITID is unique only within its source account, not across banks or cards.
    account_id = account.account_id
    institution_id = account.routing_number or getattr(account.institution, "fid", "")
    source = (account.type, institution_id, account_id)
    out: list[dict] = []
    for t in raw:
        desc = (getattr(t, "payee", "") or "").strip() or (getattr(t, "memo", "") or "").strip()
        if not desc:
            desc = "OFX transaction"
        dt = getattr(t, "date", None)
        if isinstance(dt, datetime):
            day = dt.date()
        elif dt is not None:
            try:
                day = datetime(dt.year, dt.month, dt.day).date()
            except Exception:
                logger.debug("Skipping OFX transaction with bad date: %r", dt)
                continue
        else:
            continue
        try:
            amount = Decimal(str(t.amount))
        except (InvalidOperation, ValueError, TypeError):
            continue
        fitid = (getattr(t, "id", "") or "").strip()
        external_id = None
        if fitid and account_id:
            identity = json.dumps((*source, fitid))
            external_id = "ofx:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        out.append(
            {
                "date": day.isoformat(),
                "description": desc,
                "amount": amount,
                "currency": currency if len(currency) == CURRENCY_CODE_LEN else "IDR",
                "external_id": external_id,
            }
        )
    if not out:
        raise CSVParseError("OFX/QFX contains no parseable transactions")
    return "ofx", out
