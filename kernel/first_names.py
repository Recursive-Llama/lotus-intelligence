"""A first-name gazetteer for email-pattern inference.

The job (Bruce): when we observe a bare single-token mailbox like ``example@example.invalid`` we want to infer the
firm uses a ``firstname@`` convention and apply it to our target contact (``example@example.invalid``) — WITHOUT
needing to have confirmed ``John`` is a person at that firm. But a bare token can equally be a brand
(``pentreath@``), a role (``sales@``) or a function (``complaints@``), which must NOT be read as a name.

The discriminator is simply: "is this token a plausible FIRST NAME?" — answered against this gazetteer.
A token in the set ⇒ treat as ``firstname@``; a token not in it (and not matching a known person) ⇒ not a
name, fall back to a role inbox. The list is a common-name SEED; it is intentionally not exhaustive (the
accepted trade-off is that a genuinely unusual unseen name is missed and falls back), and it can be widened
from our own Companies House director first-names over time. Every prefix decision is logged
(inbox_prefixes.jsonl) so the misses are recoverable.
"""

from __future__ import annotations

# Common UK/English + frequent international first names seen on SME director records. Lowercased.
COMMON_FIRST_NAMES: frozenset[str] = frozenset((
    # men — most common
    "james john robert michael william david richard joseph thomas charles christopher daniel matthew "
    "anthony mark donald steven paul andrew joshua kenneth kevin brian george timothy ronald jason "
    "edward jeffrey ryan jacob gary nicholas eric jonathan stephen larry justin scott brandon benjamin "
    "samuel gregory alexander patrick frank raymond jack dennis jerry tyler aaron jose adam henry nathan "
    "douglas peter zachary kyle walter ethan jeremy harold keith christian roger noah gerald carl terry "
    "sean austin arthur lawrence jesse dylan bryan joe jordan billy bruce albert willie gabriel logan "
    "alan juan wayne roy ralph randy eugene vincent russell elijah louis bobby philip johnny "
    "harry oliver jacob charlie oscar alfie freddie archie theo arthur leo joseph harrison "
    "callum liam connor kai rhys dominic gareth ian neil colin barry malcolm derek graham nigel trevor "
    "clive geoffrey leslie stuart martin simon nathaniel cameron lewis aiden "
    # women — most common
    "mary patricia jennifer linda elizabeth barbara susan jessica sarah karen lisa nancy betty margaret "
    "sandra ashley kimberly emily donna michelle carol amanda dorothy melissa deborah stephanie rebecca "
    "sharon laura cynthia kathleen amy angela shirley anna brenda pamela emma nicole helen samantha "
    "katherine christine debra rachel carolyn janet catherine maria heather diane ruth julie olivia "
    "joyce virginia victoria kelly lauren christina joan evelyn judith megan andrea cheryl hannah "
    "jacqueline martha gloria teresa ann sara madison frances kathryn janice jean abigail alice julia "
    "judy sophia grace denise amber doris marilyn danielle beverly isabella theresa diana natalie brittany "
    "charlotte marie kayla alexis lori sophie chloe lucy ella mia ava amelia jessica isla freya poppy "
    "florence rosie daisy maisie holly elsie evie phoebe imogen molly tracy karen joanne nicola "
    "claire louise rachael gemma kerry donna paula sally fiona alison wendy lorraine carole "
    # frequent international (UK diaspora)
    "mohammed mohammad ahmed ali hassan ibrahim omar yusuf khalid raj kumar singh patel anil sunil ravi "
    "deepak amit rohit vijay sanjay manoj rahul priya pooja neha anita sunita meena wei li chen wai "
    "kwok ahmad fatima aisha zara nadia farah leila amir reza hamza bilal usman tariq imran kamal"
).split())


def is_first_name(token: str | None) -> bool:
    """True if a bare local-part token is a plausible personal first name (in the gazetteer)."""
    t = (token or "").strip().lower()
    return bool(t) and t in COMMON_FIRST_NAMES
