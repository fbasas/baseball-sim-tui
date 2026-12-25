"""Checks a generated call against the facts before anyone hears it.

This is a net of plain rules, not proof. It catches the ways a call is likely
to contradict the simulator: a wrong result, winner, score, inning, out count,
runner or scorer, or a detail that was never given. A false claim worded in a
way no rule expects, or about something that happened earlier, can still pass.

The rules read the *present* part of a call. Clauses about the past ("who
singled in the 4th") are set aside first, so they are neither mistaken for the
play nor checked.
"""

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# Part of every saved call's key: bump it when a rule changes, so that calls
# accepted by older rules are not replayed.
CHECKER_VERSION = 6

Moment = Dict[str, Any]

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUM = r"(?:\d+|" + "|".join(sorted([*_UNITS, "nothing", "nil"], key=len, reverse=True)) + r")"
_ORDINALS = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh "
    "twelfth thirteenth fourteenth fifteenth".split(), 1)}
_ORD = r"(?:\d+(?:st|nd|rd|th)|" + "|".join(_ORDINALS) + r")\b(?! (?:deck|row|half|base|tier|hole|spot|place|game|and))"

_GONE = r"(?<!one )(?<!two )(?<!three )gone\b"
_HR = (rf"home run|homer|grand slam|{_GONE}|over the (?:wall|fence)"
       r"|in(?:to)? the (?:[\w-]+ )?(?:seats|stands|bleachers)|out of (?:here|the (?:park|yard|ballpark))"
       r"|circle[sd]? the bases|leaves the (?:park|yard)|round-tripper")

# "a hit", "his second hit", "three hits": not "hits it to short", which says nothing yet.
_A_HIT = (r"(?<!is )(?<!was )(?<!gets )(?<!got )\bhit\b(?! (?:it|one|this|that|a|an|the|to|into|down|hard|high|back|out|off|right|by|him)\b)"
          rf"|\b(?:{_NUM}|the|more) hits\b")

# Words that name a result outright, by outcome.
_MUST = {
    "HOME_RUN": _HR,
    "STRIKEOUT_SWINGING": r"str(?:ike|ikes|uck|ikeout)|whiff|fan(?:s|ned)\b|swing.{0,30}miss|\bswinging\b|cuts? and miss",
    "STRIKEOUT_LOOKING": r"str(?:ike|ikes|uck|ikeout)|r[iu]ngs? (?:him )?up|caught looking|frozen|looking",
    "WALK": r"walk|ball four|base on balls|free pass|four balls",
    "HIT_BY_PITCH": r"\bhits?\b(?! (?:it|one|a|the ball|this one|that one)\b)|plunk|drill|struck by|nick|clip|caught him|wears",
    "SINGLE": rf"singl|base hit|base knock|{_A_HIT}",
    "INFIELD_SINGLE": rf"singl|infield hit|base hit|beats? (?:it|the throw)|{_A_HIT}",
    "DOUBLE": r"doubl|two-bag|two-base|two bases|(?:into|at|to) second",
    "TRIPLE": r"tripl|three-bag|three-base|three bases|(?:into|at|to) third",
    "REACHED_ON_ERROR": r"error|misplay|miscue|boot|bobbl|mishandl|muff",
    "GIDP": r"double play|two outs? on the|\bturn(?:s|ed)? two|two for the price",
    "SACRIFICE_FLY": r"sac(?:rifice)?\b|\btags?\b",
    "SACRIFICE_HIT": r"sac(?:rifice)?\b|bunt",
    "FIELD_CHOICE": r"fielder's choice|force",
}
# How the ball was hit, for an out in play. An out word is needed as well.
_CONTACT = {
    "GROUNDOUT": r"ground|bounc|roll|chop|hopper|\btap(?:s|ped)?\b|\bnub|comebacker|bunt|dribbl|scoop|comes? up with it|fields it",
    "FLYOUT": r"\bfl(?:y|ies|ied|ew)\b|lift|\bair\b|loft|high|sk(?:y|ies|ied)|under it|haul(?:s|ed) (?:it |that )?in",
    "LINEOUT": r"lin(?:e|es|ed|er)\b|rope|hard|scorch|smok|shot|sting|stung",
    "POPUP": r"pop",
    "FOUL_OUT": r"foul",
}

# Looser wording is judged as evidence. Each group below says what became of the
# batter. A result that is not named outright needs evidence of its own kind and
# must show none of any other.
_CAUGHT = (r"\bcaught\b(?! looking)|\bcatch(?:es)?\b|\bhaul(?:s|ed)\b|\bunder (?:it|this|that)\b|\bpull(?:s|ed) it in\b|\bpulls? this one in\b"
           r"|\bsqueeze[sd]?\b|\bputs? (?:it|this one|that one) away\b|\bgather(?:s|ed) (?:it |this one |that one )?in\b|\bgrab(?:s|bed)?\b"
           r"|\bsnare[sd]?\b|\bspear(?:s|ed)\b|\bgloves? it\b|\bgloved\b|\bcamped\b|\bsettles\b|\bwaiting\b(?! (?:on|to|in|for (?!it\b)))")
_THROWN = (r"\bthrow(?:s|n|ing)?\b(?! (?:it |the ball )?(?:away|wild|wide))|(?<!down )\bto first\b(?! base\b)|\bover to \w+|(?<!safe )(?<!on )(?<!aboard )\bat first\b|\bsteps on the bag\b|\bacross the diamond\b|\bbeats him\b|\bnips him\b")
_RETIRED = (r"\bhas (?:it|this one|that one)\b|\bhas got it\b|'s got it\b|\btakes? care of\b|\bmakes? the (?:play|grab)\b|\bretired\b|\bright (?:at|to)\b"
            r"|\bis (?:right )?there\b(?! too)|\b(?:is|he's|and|for (?:the|an)(?: first| second| third| last| final)?) out\b(?! (?:to|there|of|on|in|toward))")
_GOT = r"(?<!can't )(?<!cannot )(?<!won't )(?<!not )\bg[eo]ts? him\b"
# The batter is on: enough to contradict an out that is named outright.
_REACHED = (r"\bsafe\b|\blate\b(?! in\b| inning)|\bnot in time\b|\boff the bag\b|\bno throw\b|\bbeats? (?:it|the throw)\b|\blegs? it out\b"
            r"|\b(?:he's|he is|he) (?:aboard|reaches|on with)\b|\bdrops? (?:it |one |this one |that one )?in(?:to)?\b|\bfalls? in\b|\bover his head\b")
# The rest may be about someone else ("two aboard", "nobody has reached base"),
# so it counts only when the result has to be read from the evidence.
_SAFE = (_REACHED + r"|\bget down\b|(?<!left )(?<!men )\baboard\b|\bno play\b"
         r"|\b(?:can(?:no|')t|won't|couldn't|didn't|nobody|no one|never) (?:get|gets|got|throws?) (?!past)"
         r"|\bfinds? (?:a hole|(?:some |the )?(?:grass|gap))|\b(?:gets?|goes|bounces|rolls) through\b|\breach(?:es|ed)\b")
_HIT = r"\bbase hit\b|\binfield hit\b|\bknock\b|\bsingl|\b(?:for|on with) a hit\b|\bthat's a hit\b|\bclean hit\b"
_LONGER = (r"\bdoubl(?!e play)|\btripl|\bextra bases|\btwo bases\b|\btwo-bagger|\bthree-bagger|\bclears the bases\b"
           r"|\bhe(?:'s|'s standing| stands| pulls| slides| cruises| goes| chugs|'ll go) (?:in|into|to|at|in at) (?:second|third)\b|(?<!scores )\bstanding up\b")
_ERROR = _MUST["REACHED_ON_ERROR"] + (
    r"|\bdrop(?:s|ped) (?:it|the ball)\b|\boff his glove\b|\bcan(?:no|')t (?:handle|hold|make the play|come up)|\b(?:do|did)(?: not|n't) come up with"
    r"|\bthrow(?:s|n)? (?:it |the ball )?(?:away|wild|wide)\b|\bthrough (?:his legs|him)\b")
_DOUBLED = (r"double play|\bturn(?:s|ed)? two\b|\b(?:gets?|got) (?:the |them )?(?<!won't get )(?<!can't get )(?:two|both)(?=[,.!;]|$| of (?:them|'em))|\btwo for\b"
            r"|\bfor one,.{0,30}(?<!not )\bfor two\b|there's one,.{0,20}\b(?:there's|for) two\b")
_FORCED = r"\bforce[sd]?\b|\bfielder's choice\b|\blead (?:man|runner)\b"
_FANNED = _MUST["STRIKEOUT_SWINGING"] + "|" + _MUST["STRIKEOUT_LOOKING"] + (
    r"|\bfroze\b|\bfreezes\b|\bswings (?:right )?(?:through|over)\b|\b(?:blows|throws) (?:it|one|that one) (?:right )?(?:by|past)\b|\bcalled (?:out|pitch)\b")
_WALKED = _MUST["WALK"] + r"|\btakes? (?:his base|first)\b|\b(?:puts?|putting) \w+ (?:on|aboard)\b|\bfind the plate\b|\bmisses (?:again|with)\b"
_PLUNKED = (r"\b(?:is|gets|got) hit\b|\bhit by\b|\bhits him\b|plunk|drill|struck by|\bnicks?\b|\bwears\b"
            r"|\b(?<!hits one )in the (?:back(?! of)|ribs|arm|elbow|leg|shoulder)\b")
_WHERE = r"\b(?:into|in|to|through) (?:shallow |deep |short )?(?:left|right|center|left-center|right-center)\b|\b(?:up|through) the middle\b"
_EVIDENCE = {
    "caught": _CAUGHT, "thrown": _THROWN, "retired": _RETIRED, "got": _GOT, "safe": _SAFE, "hit": _HIT,
    "longer hit": _LONGER, "error": _ERROR, "doubled": _DOUBLED, "forced": _FORCED, "fanned": _FANNED, "walked": _WALKED, "plunked": _PLUNKED, "homered": _HR.replace(_GONE, r"\bgone!"),
}
_OWN = {  # the groups that fit each outcome; the first counts as telling it
    "GROUNDOUT": ("thrown", "retired", "got"), "FLYOUT": ("caught", "retired"), "LINEOUT": ("caught", "retired"),
    "POPUP": ("caught", "retired"), "FOUL_OUT": ("caught", "retired"),
    "SINGLE": ("safe", "hit"), "INFIELD_SINGLE": ("safe", "hit"), "REACHED_ON_ERROR": ("error", "safe"),
    "GIDP": ("doubled", "forced", "thrown", "retired", "got"), "WALK": ("walked",),
    "HIT_BY_PITCH": ("plunked", "walked", "got", "thrown"),
    "STRIKEOUT_SWINGING": ("fanned", "retired", "got"), "STRIKEOUT_LOOKING": ("fanned", "retired", "got"),
}
# How the ball was struck, in words that rule out the other kinds of out.
_KINDS = {
    "GROUNDOUT": r"\bground(?!s? crew)|\bbounc|\bhopper|\broller|\brolls\b|\bchop|\bdribbl|\btap(?:s|ped)\b|\bnub|\bsquib|comebacker|\bbunt|\bhits it down\b|\bon the ground\b",
    "FLYOUT": r"\bfl(?:y|ies|ied)\b|\bsk(?:ies|ied)\b|\bloft|\blift|can of corn|\bin the air\b",
    "LINEOUT": r"\blin(?:er|es|ed)\b|\bon a line\b|\bline drive|\brope[sd]?\b|\bsmok|\bscorch|\bst[iu]ng",
    "POPUP": r"\bpop(?:s|ped|ping|-?up)?\b",
}
_KINDS["FOUL_OUT"] = _KINDS["POPUP"] + r"|\bfoul"
_SKYWARD = r"\bgets? under\b|\bhigh one\b|\bhigh\b|\bup there\b"
_PUT_IN_PLAY = r"\b(?:hits?|sends?|knocks|slaps|raps|beats|pounds|drives|drills|gets|gives|rips)\b"
_ENDED = (r"\bside is retired|\bretires? the side|\b(?:inning|side|half)(?:'s| is) (?:over|done|retired)|\b(?:that's|ends?|that ends) the (?:inning|side|half)\b(?! of)"
          r"|\bend of the inning|\bthree away|\bthat(?:'ll| will) do it\b|\bstranded\b|\bthat's all for the\b|\bcloses the book on\b")
# Enough to say that the batter is out, with a word for how he hit it.
_OUT = (r"\bouts?\b|caught|catch|\bair\b|haul(?:s|ed) (?:it |that )?in|under it|put away|\baway\b|\bdown\b|\bgone\b|squeezed|\bend(?:s|ed)?\b"
        r"|grabbed|gloved|snared|throws? him|\b(?:that's|that is|that makes) (?:one|two|three)\b|\bball ?game\b"
        rf"|{_CAUGHT}|{_THROWN}|{_RETIRED}|{_ENDED}")
_MEN_OUT = (r"(?<!no )(?<!down to )\b(with )?(no|nobody|none|one|two|three|1|2|3)[ -](outs?|away|down|gone)\b(?! (?:on|away|from|becomes))")

_K = {"STRIKEOUT_SWINGING", "STRIKEOUT_LOOKING"}
_LOOKING = r"called (?:third )?strike|strike three,? called|caught looking|(?:strikes?|struck|goes|went) (?:him )?(?:out|down) looking|strikeout looking"
_SWINGING = r"swing and a miss|swings and misses|(?:strikes?|struck|goes|went) (?:him )?(?:out|down) swinging|g[eo]ts? [\w-]+ swinging|strikeout swinging"
_A = r"\b(?:a|an|another)(?: [\w-]+){0,2} "

# An attempted steal. "Steals" and "stole" name a steal that was made, "steal" and
# "stealing" only a try. Each side must show its own evidence and none of the other's.
_STEALS = r"\b(?:steals|stole|swipes|swiped|pilfers|pilfered)\b(?! (?:a (?:look|glance|peek)|the show))"
_STOLEN = (_STEALS + r"|\bstolen base\b(?! (?:attempt|try))|\b(?:has|with|gets|got) (?:his|a|another) (?:\w+ )?steal\b")
_MADE_IT = (_STOLEN + r"|\bsafe(?:ly)?\b|\bin there\b|\b(?:he's|he is) in\b(?! (?:trouble|no man's|a rundown|between))|\bmakes it\b|\bstanding up\b|\bnot in time\b"
            r"|\b(?:too|is) late\b|\bno throw\b|\bbeats? the (?:throw|tag)\b|\bunder the tag\b"
            r"|\b(?:can't|won't|couldn't|don't|didn't|doesn't|cannot|did not|never) (?:\w+ )?(?:get|catch|throw|nab|nail|cut) (?:him|he)\b")
_CUT_DOWN = (r"\bcaught (?:stealing|trying|by|at|in|out)\b|\b(?:is|he's|gets|got|was) caught\b|\bthrown out\b|\b(?:throws?|threw|cuts?|guns?|gunned|shoots?|tags?) (?:him|he) (?:out|down)\b"
             r"|\b(?:cut|gunned|shot) down\b|\b(?:nabs?|nabbed|nails?|nailed|erases?|erased|wiped out|dead)\b|\btagged\b|\brubbed out\b"
             r"|(?<!can't )(?<!won't )(?<!couldn't )(?<!don't )(?<!didn't )(?<!did not )(?<!cannot )(?<!to )(?<!never )\b(?:gets?|got) (?:him|he)\b"
             r"|(?<!not )\bin time\b|\bcaught stealing\b"
             r"|(?<!one )(?<!two )(?<!three )(?<!no )(?<!nobody )(?<!none )(?<!no one )(?<!1 )(?<!2 )\bout\b(?! (?:to|toward|of|there|on|in|front|here|loud|from|runs|he goes)\b)")
# "Will he be safe? Out!" "They try to throw him out": not news.
_NOT_YET = r"(?:\b(?:to|if|whether|would|could|might|will|may|can|almost|nearly|trying|hoping|looking)(?: [\w'-]+){0,2} $)"
_PITCHED = r"\b(?:ball|strike) (?:one|two|three|four)\b|\bpitch ?-?out\b|\bthe pitch is\b|\b(?:swings?|swinging) (?:and|through)\b"

# Phrases that announce a result as happening now, and the outcomes they fit.
_ONLY = [
    (r"\b(?:it is|it's|that ball is|that one is|and it's) (?:gone|outta here|out of here)|(?<!one )(?<!two )(?<!three )\bgone!|leaves the (?:yard|park)|\bhomers\b|home run!|" + _A + r"(?:home run|homer|grand slam)\b", {"HOME_RUN"}),
    (r"\bstrike three|\bstrikes? (?:him )?out\b|struck him out|down on strikes|\brung up|rings him up|\bwhiffs\b", _K),
    (_LOOKING, {"STRIKEOUT_LOOKING"}),
    (_SWINGING, {"STRIKEOUT_SWINGING"}),
    (r"\bball four|takes? his base|draws? a walk|\bworks? (?:a|the) walk|\bwalks him\b", {"WALK", "HIT_BY_PITCH"}),
    (r"\bturns? two\b|\bdouble play!|into a double play|two for the price", {"GIDP"}),
    (r"sacrifice fly|sac fly", {"SACRIFICE_FLY"}),
    (r"\b(?:is|gets) hit by (?:the|a) pitch|\bplunks\b", {"HIT_BY_PITCH"}),
    (r"\bbase hit!", {"SINGLE", "INFIELD_SINGLE"}),
    (r"\berror!|\bit's an error|\bthat's an error|\bboots it|\bbobbles", {"REACHED_ON_ERROR"}),
    (r"\bsingles\b|" + _A + r"(?:single|base hit)\b", {"SINGLE", "INFIELD_SINGLE"}),
    (r"\bdoubles\b|" + _A + r"double\b(?! play)|" + _A + r"two-bagger", {"DOUBLE"}),
    (r"\btriples\b|" + _A + r"(?:triple|three-bagger)\b", {"TRIPLE"}),
    (r"\bgrounds out|\bgrounds into", {"GROUNDOUT", "GIDP", "FIELD_CHOICE"}),
    (r"\bflies out", {"FLYOUT", "SACRIFICE_FLY"}),
    (r"\blines out", {"LINEOUT"}),
    (r"\bpops (?:out|up)", {"POPUP", "FOUL_OUT"}),
]

_NOBODY = r"\b(?:nobody|no one|no runs?|none|neither \w+)(?: (?:has|had|have|is|yet|even|else)){0,2} scor(?:es|ed|ing)\b"
_SCORED = r"(?:scores|scored|(?:comes?|came) (?:home|around to score|in to score)|crosse[sd] the plate|trots home|walks home|races home)"
_SCORING = r"\bscores\b|\bscored\b|score!|comes? (?:in|home|around) to score|crosses the plate|across the plate|runs? (?:is|are|comes?|came) in|\b(?:brings?|drives?) (?!it |one |that |this |back )\w+ (?:in|home)\b|(?<!no )\bruns? score\b"
_LOCATION = r"\b(?:left|right|center|left-center|right-center|centre)[- ]field\b|\b(?:to|into|toward|towards|in|through|down) (?:deep |shallow |straightaway |the )*(?:left|right|center|left-center|right-center)\b(?! (?:hand|now|away|here|there|off|back|on base|side of the ledger))|\b(?:left|right)-center\b|up the middle|down the line|\bthe gap\b|\bthe hole\b|\boff the wall|\bthe corner\b|(?:left|right|first-base|third-base) side\b"
_FIELDER = r"\b(?:shortstop|(?:first|second|third) baseman|(?:left|right|center) fielder|back to the mound)\b|\bto short\b|\b(?:to|by) the catcher\b|\bcatcher (?:has|is under|circles|takes|makes|snags)"
_POSITION = {
    "P": "pitcher|mound", "C": "catcher", "1B": "first baseman", "2B": "second baseman",
    "3B": "third baseman", "SS": "short(?:stop)?", "LF": "left fielder",
    "CF": "center fielder", "RF": "right fielder",
}
_COUNT = r"\b(?:full count|payoff pitch|on (?:three|four|five|six|seven|eight|nine|ten|\d+) (?:straight )?pitches|first pitch\b|(?:two|three)-(?:and-)?(?:nothing|one|two) (?:pitch|count)|(?:oh|nothing)[- ]and[- ](?:one|two)|(?:one|two|three)[- ]and[- ](?:oh|nothing|one|two))\b"
_PITCH = r"\b(?:fastball|curveball|curve|slider|change-?up|knuckle(?:ball|r)|sinker|cutter|splitter|spitball|screwball|forkball|miles an hour|mph)\b"
_OVER = r"\bball ?game is over|\bgame is over|\bgame's over|\bball ?game!|(?:^|[.!?,] )(?:and )?ball ?game(?=[.!?]|$)|\bwalk-?off|\bthat's the ball ?game|\bwins? it\b|\bfinal score"
_NEXT = r"\bbrings? up\b|\bhere comes?\b|\b(?:is|\w's) next\b|\b(?:coming|comes) (?:up(?! with| empty| short| big| throwing)|to (?:bat|the plate))\b|\bon deck\b|\bdue up\b|\bup next\b|\bnext (?:up|batter|man)\b"

# Real announcers' best-known calls, which the voices must not borrow.
_SIGNATURE = (
    r"holy cow|it might be,? it could be|how about that|going,? going,? gone|catbird seat|"
    r"see you tomorrow night|touch 'em all|go crazy,? folks|pull up a chair|get up,? get up|"
    r"bye,? bye,? baby|house by the side of the road|to the moon,? alice|the giants win the pennant|"
    r"i don't believe what i just saw|the impossible has happened|back,? back,? back"
)

_LEAD = (
    r"\bleads\b(?! off| the league)|\b(?:still|now|and|\w+s) lead\b(?! off)|\bleading\b(?! off)"
    r"|\bled\b(?! off| the league)|\b(?:takes?|took|has|have|hold|holds|keeps?|regains?|grabs?) (?:the|a|their|its) (?:[\w-]+ )?lead\b"
    r"|(?<!go-)(?<!go )\bahead\b(?! (?:run|man|runner|of))|\bon top\b(?! of)|\bin front\b(?! of)|\bup by\b"
    r"|(?<!\d )\bwins\b(?! and)|\b(?!his|her)[a-z]+s win\b|\bwon\b(?! \d)|\bbeats? (?!it|the throw|out|him)|\b(?:has|have|had) beaten\b|\bdefeats?\b"
)
_TRAIL = r"\btrail(?:s|ing|ed)?\b(?! nobody)|\bbehind(?=[,.!]| by|$)|\bloses?\b(?! (?:it|the|sight))|\bfalls? to\b|\bdown by\b|(?:\b(?:is|are|was|were|been|home)|,) beaten\b"
_TIED = r"\btied\b|\btie game\b|\bknotted\b|\ball even\b|\bdeadlock|\bties (?:it|the game|this)\b"
# "trying to take the lead", "a single would tie it": wishes, not claims.
_IF = r"(?:\bto|\bcould|\bwould|\bmight|\bcan|\bif|\bno longer|\bnever|\bnot|n't|\bneeds?|\bwants?|\b(?:a|one|one more|another|any) run|\ba hit|\blooking for|\bhoping for|\bafter)(?: [\w'-]+){0,3} $"
# "47 homers", "his doubles": nouns, not verbs.
_COUNTED = r"(?:\d|" + "|".join([*_UNITS, *_TENS]) + r"|\bhis|\bmore|\bmany|\bof) $"
# A margin: "up by two", "a one-run lead".
_MARGIN = (
    rf"\b(?:up|down|leads?|leading|trails?|trailing|ahead|behind|wins?|won|beats?) by (a|{_NUM})\b(?! (?:step|mile|stride))"
    rf"|\b({_NUM})[- ]run (?:lead|advantage|cushion|edge|deficit|game|margin)\b"
)
_WINS = r"(?:takes? it|took it|prevails?|prevailed|come(?:s)? out on top|gets? the win|pulls? it out|holds? on)(?=[,.!]| in\b| by\b| \d|$)"
# Other names in common use, by the last word of the club's own.
_NICKNAMES = {
    "yankees": ["yanks", "bombers"], "dodgers": ["bums"], "cardinals": ["cards", "redbirds"],
    "athletics": ["a's"], "phillies": ["phils"], "pirates": ["bucs"], "indians": ["tribe"],
    "cubs": ["cubbies"], "senators": ["nats"], "nationals": ["nats"], "orioles": ["o's"],
    "red sox": ["sox", "bosox"], "white sox": ["sox", "chisox"], "diamondbacks": ["d-backs"],
    "braves": ["bravos"], "royals": ["kc"], "blue jays": ["jays"], "devil rays": ["rays"],
}
_PAST = r"\bearlier\b|\blast time\b|\btime up\b|\blast (?:trip|at-bat)\b|\balready\b|\bback in\b|\bhad (?:\w+ed|been|gone|hit|a|an|his|two|three|four)\b|\bmoments? ago\b|\bbefore that\b"


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\s+", " ", text.replace("\u2019", "'").replace("\u2014", " - ")).strip().lower()
    return re.sub(r"\bst\. (?=\w)", "st ", text)  # "St. Louis" does not end a sentence


def _value(word: str) -> int:
    if word in ("nothing", "nil"):
        return 0
    return int(word) if word.isdigit() else _UNITS[word]


def _claims(pattern: str, t: str) -> List["re.Match"]:
    """Matches of ``pattern`` that state a fact rather than a wish."""
    return [m for m in re.finditer(pattern, t) if not re.search(f"{_IF}|{_COUNTED}", t[:m.start()])]


def _ordinal(word: str) -> int:
    return _ORDINALS.get(word) or int(re.match(r"\d+", word).group())


def numbers_in(text: str) -> Set[str]:
    """Numbers of ten or more, and decimals, as canonical strings."""
    t = normalize(text)
    found: Set[str] = set()
    for m in re.finditer(r"\d*\.\d+|\d+", t):
        raw = m.group().lstrip("0") if "." in m.group() else m.group()
        if "." in raw or int(raw) >= 10:
            found.add(raw)
    words = re.findall(r"[a-z]+", t)
    i = 0
    while i < len(words):
        w = words[i]
        if w in _TENS:
            n = _TENS[w]
            if i + 1 < len(words) and 1 <= _UNITS.get(words[i + 1], 0) <= 9:
                n += _UNITS[words[i + 1]]
                i += 1
            found.add(str(n))
        elif _UNITS.get(w, 0) >= 10:
            found.add(str(_UNITS[w]))
        i += 1
    return found


class Known:
    """Everything the facts have mentioned so far this game: the numbers, whose
    they are, and the names of the players."""

    def __init__(self, *moments: Moment):
        self.numbers: Set[str] = set()       # may be said about anyone
        self.owned: Dict[str, Set[str]] = {}  # number -> surnames it belongs to
        self.people: Set[str] = set()
        for m in moments:
            self.add(m)

    def add(self, m: Moment) -> None:
        from .facts import render  # facts does not import this module

        owned_lines: List[Tuple[str, str]] = []  # (surname, text about them)
        if m["kind"] == "intro":
            for side in m["cast"].values():
                for who, line in side["people"]:
                    owned_lines.append((who, line))
        elif m["kind"] == "substitution":
            owned_lines.append((m["in_last"], m["about"]))
        for who, line in owned_lines:
            self.people.add(normalize(who))
            for n in numbers_in(line):
                self.owned.setdefault(n, set()).add(normalize(who))
        self.people |= {normalize(n) for n in m.get("last_names", {}).values()}
        text = render(m)
        for _, line in owned_lines:
            text = text.replace(line, "")
        self.numbers |= numbers_in(text)


def _find(name: str, t: str) -> Optional["re.Match"]:
    return re.search(rf"(?<![\w-]){re.escape(normalize(name))}(?![\w-])", t)


def _said(name: str, t: str) -> bool:
    return _find(name, t) is not None


def _check_numbers(text: str, known: Known) -> List[str]:
    """Every number must be in the facts, and said of someone it belongs to.

    A number belongs to a name in its own sentence. When it comes before any
    name there ("A .269 hitter, and ..."), it may refer back to anyone in the call.
    """
    problems = []
    years = {n[2:] for n in known.numbers if re.fullmatch(r"(?:18|19|20)\d\d", n)}
    whole = re.sub(r"'(\d\d)\b", lambda y: "" if y.group(1) in years else y.group(), normalize(text))
    everyone = {p for p in known.people if _said(p, whole)}
    for sentence in re.split(r"(?<=[a-z0-9])[.!?;](?=\s|$)", whole):
        # A runner on third is "ninety feet away": geometry, not a statistic.
        sentence = re.sub(r"\b(?:90|ninety) feet\b", "", sentence)
        starts = {p: at.start() for p in everyone if (at := _find(p, sentence))}
        for n in sorted(numbers_in(sentence) - known.numbers):
            owners = known.owned.get(n)
            if not owners:
                problems.append(f"The number {n} was not in the facts.")
                continue
            place = sentence.find(n)
            leads = place >= 0 and all(place < s for s in starts.values())
            named = everyone if leads or not starts else set(starts)
            if named and not named & owners:
                problems.append(f"The number {n} does not belong to {' or '.join(sorted(named)).title()}.")
    return problems


def _present(t: str, inning: int) -> str:
    """``t`` without its clauses about the past."""
    kept = []
    for clause in re.split(r"(?<=[^\d])([.;!?,](?=\s|$)| - )", t):
        past = re.search(_PAST, clause)
        for o in re.finditer(rf"\bin the (?:(?:top|bottom) of the )?({_ORD})", clause):
            past = past or _ordinal(o.group(1)) < inning
        if past:  # "singles, after grounding out his last time": the first part is now
            since = re.match(r"(.*\w.*?)\b(?:after|since|who|having)\b", clause)
            clause = since.group(1) if since and not re.search(_PAST, since.group(1)) else ""
        kept.append(clause)
    return "".join(kept)


class _Teams:
    """Finds team mentions. Words both teams share ("New York") are ignored."""

    def __init__(self, teams: List[str]):
        words = []
        for name in teams:
            name = normalize(name)
            if re.match(r"\d{4} ", name):  # one club, two seasons: the year tells them apart
                words.append({name[:4], "'" + name[2:4]})
                continue
            parts = name.split(" of ")[0].split()  # "Los Angeles Angels of Anaheim"
            cut = -2 if parts[-1] in ("sox", "jays", "stockings") and len(parts) > 2 \
                or parts[-2:] == ["devil", "rays"] else -1
            club = " ".join(parts[cut:])
            words.append({club, " ".join(parts[:cut]), *_NICKNAMES.get(club, [])} - {""})
        self._words = [words[0] - words[1], words[1] - words[0]]

    def pattern(self, i: int) -> str:
        return "(?:" + ("|".join(map(re.escape, sorted(self._words[i]))) or "$^") + ")"

    def mentions(self, t: str) -> List[Tuple[int, int, int]]:
        """(start, end, team index), in order."""
        found = [(m.start(), m.end(), i) for i in (0, 1)
                 for m in re.finditer(rf"(?<!\w){self.pattern(i)}\b", t)]
        return sorted(found)


_OBJECT = r"(?:leads?|leading|beats?|beaten|over|past|defeats?|top|topped) (?:the )?(?:\d{4} )?$"


def _leader(score: List[int]) -> Optional[int]:
    return None if score[0] == score[1] else int(score[1] > score[0])


def _check_score(t: str, names: List[str], before: Optional[List[int]], after: List[int],
                 result_at: int, over: bool, others: Iterable[List[int]] = ()) -> List[str]:
    """Scores, leaders, ties and winners.

    ``before`` counts only for words that come before the result is told.
    """
    problems = []
    teams = _Teams(names)
    raw_others = list(others)
    others = [sorted(o) for o in raw_others]

    def scores(at: int) -> List[List[int]]:
        return [after] if before is None or at > result_at else [before, after]

    start = 0
    recap = bool(others)  # a sign-off retells the whole game, so leads may be old
    for sentence in re.split(r"[.!?;](?=\s|$)", t):
        at = t.index(sentence, start) if sentence else start
        start = at + len(sentence)
        mentions = teams.mentions(sentence)
        allowed = scores(at)
        leaders = {_leader(s) for s in allowed}
        totals = re.search(r"\bhits?\b|\berrors?\b", sentence)  # not the score

        margins = {abs(s[0] - s[1]) for s in ([after] if before is None else [before, after])}
        for m in _claims(_MARGIN, sentence):
            said = m.group(1) or m.group(2)
            if recap and not re.match(r"wins?|won|beats?", m.group()):
                continue
            if (1 if said == "a" else _value(said)) not in margins:
                problems.append(f'The margin is not "{m.group()}".')
        for i in (0, 1):
            for m in re.finditer(rf"\b{teams.pattern(i)}(?: \w+)? {_WINS}", sentence):
                if over and i not in leaders:
                    problems.append(f'"{m.group()}" names the wrong winner.')
                elif not over and not m.group().endswith((" hold on", " holds on")):
                    problems.append("Nobody has won; the game is not over.")

        for verb, sign in [(m, 0) for m in _claims(_LEAD, sentence)] + [
                (m, 1) for m in _claims(_TRAIL, sentence)]:
            if recap and not re.search(r"\bwins?$|won|beat|defeat|lose|fall", verb.group()):
                continue
            subject = [i for _, end, i in mentions if end <= verb.end()
                       and not (recap and "," in sentence[end:verb.start()])][-1:] or [
                i for s, _, i in mentions if s >= verb.end()][:1]
            if subject and (subject[0] if not sign else 1 - subject[0]) not in leaders:
                problems.append(f'"{sentence.strip()}" has the wrong team ahead.')
            elif subject and not over and re.search(r"\bwins?$|won|beat|defeat", verb.group()):
                problems.append("Nobody has won; the game is not over.")
        if not recap and _claims(_TIED, sentence) and None not in leaders:
            problems.append("The game is not tied.")

        for m in re.finditer(rf"\b({_NUM})(?: to |-)({_NUM})\b(?! (?:on the (?:year|season)|record))", sentence):
            if "-" in m.group() and not re.fullmatch(r"\d{1,2}-\d{1,2}", m.group()):
                continue
            pair = sorted((_value(m.group(1)), _value(m.group(2))))
            here = [s for s in scores(at + m.start()) if sorted(s) == pair]
            if not here:
                if pair not in others or not totals:
                    problems.append(f'The score is not "{m.group()}".')
                continue
            if pair[0] == pair[1] or re.search(_TRAIL, sentence):
                continue
            near = re.match(r",? (?:the )?", sentence[m.end():])
            owner = [i for s, _, i in mentions if near and s == m.end() + near.end()] or [
                i for s, e, i in mentions
                if e <= m.start() and re.fullmatch(
                    r",? (?:(?:still|now|up|on top|ahead|in front|leads?|wins?|beats?|win it|take it|it's|by) )*",
                    sentence[e:m.start()])
                and not re.search(_OBJECT, sentence[:s])][-1:]
            if owner and owner[0] not in {_leader(s) for s in here}:
                problems.append(f'"{sentence.strip()}" gives the score to the wrong team.')
        for m in re.finditer(rf"\b({_NUM})(?:-| )(?:all|apiece)\b(?! (?:year|day|season|night|afternoon|game|the|of|his))", sentence):
            if [_value(m.group(1))] * 2 not in allowed:
                problems.append(f'The score is not "{m.group()}".')
        for i in (0, 1):  # "Yankees 4, Dodgers 1"
            for m in re.finditer(rf"\b{teams.pattern(i)},? ({_NUM}),? (?:and )?(?:the )?{teams.pattern(1 - i)},? ({_NUM})\b", sentence):
                said = [_value(m.group(1)), _value(m.group(2))]
                if (said if i == 0 else said[::-1]) not in [*allowed, *(raw_others if totals else [])]:
                    problems.append(f'"{m.group()}" is not the score.')
    return problems


def _check_inning(t: str, inning: int, half: str, half_over: bool) -> List[str]:
    fine = {(inning, half)}
    if half_over:
        fine.add((inning, "bottom") if half == "top" else (inning + 1, "top"))
    problems = []
    for m in re.finditer(rf"\b(top|bottom|first half|last half|home half) (?:half )?of the ({_ORD})", t):
        said = "top" if m.group(1) in ("top", "first half") else "bottom"
        at = (_ordinal(m.group(2)), said)
        # "They scored in the top of the 2nd" looks back. "We're in the top of the 2nd" does not.
        if at[0] < inning and re.search(r"\b(?:in|since|from) the $", t[:m.start()]) and not re.search(
                r"\b(?:we're|now|here|still|play) in the $", t[:m.start()]):
            continue
        if at not in fine:
            problems.append(f'It is the {half} of inning {inning}, not "{m.group()}".')
    for m in re.finditer(rf"\b(?:here|now|we're|still|play|(?:one|two|three|nobody) (?:out|outs|away|down)) in the ({_ORD})", t):
        if _ordinal(m.group(1)) not in {i for i, _ in fine}:
            problems.append(f'It is inning {inning}, not "{m.group()}".')
    for m in re.finditer(rf"\bin the ({_ORD})", t):
        if _ordinal(m.group(1)) > max(i for i, _ in fine):
            problems.append(f'It is only inning {inning}, so "{m.group()}" is wrong.')
    return problems


def _result_at(t: str, m: Moment) -> Optional[int]:
    """Where ``t`` tells a listener what became of the batter, or None.

    The result may be named outright ("grounds out", "singles"), or shown by
    what happened to the ball, as long as nothing in the call shows another.
    """
    outcome = m["outcome"]
    he = re.sub(rf"\b{re.escape(normalize(m['batter_last']))}(?: is)?\b", lambda b: "he is" if " " in b.group() else "he", t)
    if outcome not in _CONTACT:
        named = re.search(_MUST[outcome], t)
        if named or outcome not in _OWN:
            return named.start() if named else None
    else:
        named = re.search(_CONTACT[outcome], t)
        if named and re.search(_OUT, t) and not re.search(_REACHED, he):
            return named.start()

    own = _OWN[outcome]
    if any(re.search(pattern, he) for kind, pattern in _EVIDENCE.items() if kind not in own):
        return None
    if outcome not in _CONTACT:
        told = re.search(_EVIDENCE[own[0]], t)
        if outcome in ("SINGLE", "INFIELD_SINGLE"):
            told = told or re.search(_HIT, t) or re.search(_WHERE, t)
            if re.search(r"\bouts?\b(?<!one out)(?<!two outs)(?<!two out)(?<!nobody out)(?<!no outs)(?<!none out)|" + _KINDS["POPUP"]
                         + "|" + _KINDS["FLYOUT"] + r"|\brobs\b|\bin (?:his|\w+'s) glove\b|\bbunt|\bgoes (?:down|quietly)\b|\bdugout\b|\beasy play\b", t):
                return None
        return told.start() if told else None

    wrong = [_KINDS[k] for k in _KINDS if k != outcome and {k, outcome} != {"POPUP", "FOUL_OUT"}]
    if outcome == "POPUP":
        wrong.append(r"\bfoul")
    if outcome in ("GROUNDOUT", "LINEOUT"):
        wrong.append(_SKYWARD)
    if re.search("|".join(wrong), t):
        return None
    fielder = normalize(m.get("fielder_last") or "")
    if not re.search(_PUT_IN_PLAY, t) and not (fielder and _said(fielder, t)):
        return None  # nothing says he hit it
    told = re.search("|".join(_EVIDENCE[kind] for kind in own), t) or re.search(_ENDED, t)
    if not told and outcome == "GROUNDOUT" and fielder:  # "Reese to Hodges"
        told = re.search(rf"\b{re.escape(fielder)} to (?!second|third)[a-z]+", t)
    if told:
        return told.start()
    if not (fielder and _said(fielder, t)):
        return None
    # Only the number of outs tells it, so that number must be the new one.
    counts = [(c.start(), c.group(2)) for c in re.finditer(_MEN_OUT, t)] + [
        (c.start(), c.group(1)) for c in re.finditer(r"\b(?:that's|that is|that makes) (one|two|three)\b", t)]
    new = [at for at, word in counts if word in _UNITS and _UNITS[word] == m["outs_after"]]
    return max(new) if new else None


def _check_outs(t: str, before: int, after: int, result_at: int) -> List[str]:
    for m in re.finditer(_MEN_OUT, t):
        if re.search(r"\b[a-z]+s $", t[:m.start()]) and re.match(r" (?:to|toward|into|the|that)\b", t[m.end():]):
            continue  # "Reese taps one down the line", "sends one out to left"
        word = m.group(2)
        said = 0 if word in ("no", "nobody", "none") else _value(word)
        if said != after and not (said == before and (m.group(1) or m.end() <= result_at)):
            return [f"There were {before} outs before the play and {after} after."]
    return []


def _check_bases(t: str, allowed: List[List[Optional[str]]]) -> List[str]:
    problems = []
    for m in re.finditer(r"(?<!left )(?<!with )(?<!stranded )(?<!strike )\b(two|three) (?:men |runners )?(?:on|aboard)\b(?! (?:the|strikes|base-out))", t):
        if _UNITS[m.group(1)] not in [sum(map(bool, bases)) for bases in allowed]:
            problems.append(f"There are not {m.group(1)} men on base.")
    full = [tuple(bool(b) for b in bases) for bases in allowed]
    names = {"first": 0, "second": 1, "third": 2}
    if re.search(r"bases (?:are |is |still )?(?:loaded|full|jammed)|bags are full", t) and (True,) * 3 not in full:
        problems.append("The bases are not loaded.")
    if re.search(r"bases (?:are |still )?empty|nobody (?:on|aboard)\b", t) and (False,) * 3 not in full:
        problems.append("The bases are not empty.")
    for m in re.finditer(r"\b(?:runners|men|on) (?:are |at |on |now )*(first|second) and (second|third)\b", t):
        want = [False] * 3
        want[names[m.group(1)]] = want[names[m.group(2)]] = True
        if tuple(want) not in full:
            problems.append(f"There are not runners on {m.group(1)} and {m.group(2)}.")
    if re.search(r"(?:at|on) the corners\b", t) and (True, False, True) not in full:
        problems.append("There are not runners on first and third.")
    for m in re.finditer(r"(?:a runner|a man|one man|runner) (?:at|on) (first|second|third)\b(?! and)", t):
        if not any(a[names[m.group(1)]] for a in full):
            problems.append(f"There is no runner on {m.group(1)}.")
    return problems


def _check_people(t: str, m: Moment, known: Known, result_at: int) -> List[str]:
    """Named runners must be where the facts put them, and scorers must have scored."""
    problems = []
    last = m["last_names"]  # label -> surname
    at = [[normalize(last.get(b, b)) if b else None for b in m[k]] for k in ("bases_before", "bases_after")]
    scored = {normalize(last.get(s, s)) for s in m["scored"]}
    runners = {n for bases in at for n in bases if n} | {normalize(m["batter_last"])}
    filler = r"(?: (?:is|on|now|still|stays|stops|holds|goes|moves|moving|takes|up|over|around|all the way|standing|stands|left|pulls|slides|trots|coming))*"
    for who in known.people | runners:
        name = rf"(?<![\w-]){re.escape(who)}"
        if who in runners:
            for hit in re.finditer(rf"{name},?{filler} (?:on|at|to|into|in at) (first|second|third)\b", t):
                base = ("first", "second", "third").index(hit.group(1))
                fine = at[1][base] == who or (at[0][base] == who and hit.start() < result_at) \
                    or (m["outcome"] in _CONTACT and who == normalize(m["batter_last"]) and base == 0 and "throw" in t)
                if not fine:
                    problems.append(f"{who.title()} is not on {hit.group(1)}.")
            before, now = (bases.index(who) if who in bases else -1 for bases in at)
            if re.search(rf"{name},?{filler} (?:in|into|to) scoring position\b", t) and max(before, now) < 1:
                problems.append(f"{who.title()} is not in scoring position.")
            if re.search(rf"{name} (?:advances|moves up|moves over)\b", t) and now <= before and who not in scored:
                problems.append(f"{who.title()} did not move up.")
            if who != normalize(m["batter_last"]) and m["outcome"] not in ("GIDP", "FIELD_CHOICE") and re.search(
                    rf"{name}(?:'s| is| was| gets)? (?:out|forced|retired|erased|cut down|thrown out|doubled off|tagged)\b"
                    rf"|\b(?:gets?|got|forces?|retires?|nabs?|erases?|throws? out|cuts? down|tags?) {re.escape(who)}\b", t):
                problems.append(f"{who.title()} was not put out.")
        else:  # a fielder may be "at first", but only a runner is "on" it
            if re.search(rf"{name},?(?: is| still| now)* on (?:first|second|third)\b", t):
                problems.append(f"{who.title()} is not on base.")
        for _ in re.finditer(rf"{name},?(?: \w+){{0,2}} {_SCORED}\b", t):
            if who not in scored and not (who == normalize(m["pitcher_last"])):
                problems.append(f"{who.title()} did not score.")
        for hit in re.finditer(rf"{name} (?:grounds|flies|lines|pops|strikes|bounces|singles|doubles|triples|homers|walks)\b", t):
            if who != normalize(m["batter_last"]) and not (hit.group().endswith("walks") or hit.group().endswith("strikes")):
                problems.append(f"The batter was {m['batter_last']}, not {who.title()}.")
    return problems


def _areas(phrase: str) -> Set[str]:
    """The parts of the field a phrase names, plus any landmark in it."""
    areas = set(re.findall(r"left|center|right|gap|wall|corner|line|hole", phrase.replace("centre", "center")))
    if "middle" in phrase:
        areas.add("center")
    if re.search(r"third|short", phrase):
        areas.add("left")
    if re.search(r"first|second base", phrase):
        areas.add("right")
    return areas


def _check_where(t: str, m: Moment, known: Known) -> List[str]:
    """Location and fielder may be named only if given, and must agree."""
    problems = []
    location, fielder = m["hit_location"], m["fielder"]
    for hit in re.finditer(_LOCATION, t):
        if not location:
            problems.append(f'The hit location is not known, so drop "{hit.group()}".')
        elif not _areas(hit.group()) <= _areas(location) | ({"corner"} if "line" in location else set()):
            problems.append(f'"{hit.group()}" is wrong: the ball went to {location}.')
    if re.search(r"\bpulls? (?:it|one|that)\b(?! in\b)|\bpulled\b|opposite[- ]field|the other way", t):
        problems.append("Do not say the ball was pulled or hit the other way.")

    who = normalize(m.get("fielder_last") or "")
    for person in known.people - {who, normalize(m["pitcher_last"]) if fielder == "P" else who}:
        name = rf"{re.escape(person)}(?![\w-])"
        hit = re.search(rf"\b(?:ground|flie|fly|line|pop|bounce|roll|chop|tap|lift|hit)\w* (?:it |one |out |up |back |softly |weakly |hard |right |high |a \w+ )*to {name}", t)
        if not hit and m["outcome"] in ("FLYOUT", "LINEOUT", "POPUP", "FOUL_OUT"):
            hit = re.search(rf"\b{name},?(?: \w+){{0,2}} (?:has it|takes care of|is (?:right )?there|makes the (?:play|catch|grab)|{_CAUGHT})", t)
        if not hit and m["outcome"] == "GROUNDOUT":  # others may take a throw, but not make one
            hit = re.search(rf"\b{name},?(?: \w+){{0,2}} (?:throws|takes care of|fields it|scoops|picks it up|cuts it off|makes the play)\b", t)
        if hit and person != normalize(m["batter_last"]):
            problems.append(f"{person.title()} did not field it" + (f"; {m['fielder_last']} did." if who else "."))

    allowed = {fielder}
    if fielder and m["outcome"] in ("GROUNDOUT", "GIDP", "REACHED_ON_ERROR", "INFIELD_SINGLE"):
        allowed.add("1B")  # takes the throw
    if fielder and m["outcome"] == "GIDP":
        allowed |= {"SS", "2B"}  # makes the pivot
    fine = "|".join(_POSITION[p] for p in allowed if p in _POSITION) or "$^"
    for hit in re.finditer(_FIELDER, t):
        if re.search(rf"\b{_NUM} hits? (?:today |now )?for (?:the|their)(?: \w+){{0,2}} $", t[:hit.start()]):
            continue  # "three hits for the big first baseman"
        if not re.search(fine, hit.group()):
            given = f"The fielder was {fielder}" if fielder else "The fielder is not known"
            problems.append(f'{given}, so drop "{hit.group()}".')
    return problems


def _check_next(t: str, m: Moment, known: Known) -> List[str]:
    """"That brings up Ruth" must name the man the facts say is due up."""
    due = m.get("due")
    for sentence in re.split(r"(?<=[^\d])[.!?;](?=\s|$)", t):
        cues = _claims(_NEXT, sentence)
        if not cues:
            continue
        if all("here come" in c.group() and not any(_said(p, sentence[c.end():]) for p in known.people) for c in cues):
            continue  # "here comes more trouble"
        if due:
            named = [due, *(m["scored"] if "here come" in sentence else [])]
            if not any(_said(m["last_names"].get(p, p), sentence) for p in named) and "top of the order" not in sentence:
                return [f"{due} bats next."]
        elif not _Teams(m["teams"]).mentions(sentence) and not (
                "here come" in sentence and any(_said(m["last_names"].get(p, p), sentence) for p in m["scored"])):
            return ["Do not say who bats next; it was not given."]
    return []


def _check_history(t: str, m: Moment, known: Known) -> List[str]:
    """The pitcher's strikeouts and walks, and the batter's earlier times up."""
    problems = []
    pitcher = re.escape(normalize(m["pitcher_last"]))
    for word in ("strikeout", "walk"):
        real = re.search(rf"(\d+) {word}", m["pitcher_today"])
        if not real:
            continue
        for hit in re.finditer(
                rf"\b({_NUM}) {word}s? (?:now |today )?(?:for|by) {pitcher}\b|\b{pitcher},? (?:now )?(?:has|with) ({_NUM}) {word}s?\b"
                rf"|\b({_ORD}) {word} (?:of the (?:day|game|afternoon|night) )?(?:for|by) {pitcher}\b|\b{pitcher}'s ({_ORD}) {word}\b", t):
            said = hit.group(1) or hit.group(2)
            said = _value(said) if said else _ordinal(hit.group(3) or hit.group(4))
            if said != int(real.group(1)) and said < 10:
                problems.append(f"{m['pitcher_last']} has {real.group(0)}{'' if real.group(1) == '1' else 's'} today.")

    if "earlier" in m:
        batter = normalize(m["batter_last"])
        for clause in re.split(r"[.!?;](?=\s|$)", t):
            if {p for p in known.people if _said(p, clause)} - {normalize(m["pitcher_last"])} != {batter}:
                continue  # someone else may be the one who did it
            for hit in re.finditer(
                    rf"\b(singled|doubled|tripled|homered|walked)\b(?: [\w'-]+){{0,4}}? in the ({_ORD})", clause):
                verb = "singled|infield single" if hit.group(1) == "singled" else hit.group(1)
                if not any(re.search(verb, e) and f"in the {_ordinal(hit.group(2))}" in e for e in m["earlier"]):
                    problems.append(f'{m["batter_last"]} was not "{hit.group()}".')
    return problems


_DID = [  # "after homering", "after a home run", "after he homered": how the facts put it
    (r"homer(?:s|ing|ed)?|home", "home run|homer"), (r"tripl(?:e|ing|ed)", "tripl"), (r"doubl(?:e|ing|ed)", "doubl"),
    (r"singl(?:e|ing|ed)", "singl"), (r"walk(?:ing|ed)?", "walk"), (r"ground(?:ing|ed|er)|bounc(?:ing|ed)", "ground"),
    (r"fl(?:ying|ied)", "fl(?:ied|y)"), (r"lin(?:ing|ed)", "lined"), (r"popp(?:ing|ed)", "popped"),
    (r"str(?:iking|uck)", "struck"),
]


def _check_after(t: str, m: Moment) -> List[str]:
    """"Singles, after grounding out his last time": did he?"""
    for hit in re.finditer(r"\b(?:after|since|having) (?:(?:he |had |he'd |a )*)(\w+)\b", t):
        real = next((real for form, real in _DID if re.fullmatch(form, hit.group(1))), None)
        if real and "earlier" in m and not any(re.search(real, e) for e in m["earlier"]):
            return [f'{m["batter_last"]} did not do that earlier today: "{hit.group()}".']
    return []


def _check_today(t: str, m: Moment) -> List[str]:
    """"2 for 3" must be the batter's line, before or after this play."""
    hits, at_bats = map(int, re.match(r"(\d+) for (\d+)", m["batter_today"]).groups())
    was = m.get("batter_before", [hits, at_bats])
    for hit in re.finditer(rf"\b({_NUM})[- ]for[- ]({_NUM})\b", t):
        if [_value(hit.group(1)), _value(hit.group(2))] not in ([hits, at_bats], was):
            return [f"{m['batter_last']} is {hits} for {at_bats} today."]
    for hit in re.finditer(rf"\bhis ({_ORD}) (?:base )?hit\b", t):
        if _ordinal(hit.group(1)) != hits:
            return [f"{m['batter_last']} has {hits} hits today."]
    return []


def _steal_evidence(pattern: str, t: str) -> List["re.Match"]:
    """Matches that say it happened: not a question, a hope or a memory."""
    return [m for m in re.finditer(pattern, t)
            if not re.search(_NOT_YET, t[:m.start()]) and not re.match(r"[^.!,;]*\?", t[m.end():])]


def _check_steal(t: str, m: Moment, known: Known) -> List[str]:
    """An attempted steal: who, which base, and whether he made it."""
    problems = []
    runner = normalize(m["runner_last"])
    if not _said(runner, t):
        problems.append(f"Name the runner, {m['runner_last']}.")
    now = _present(t, m["inning"])
    he = re.sub(rf"(?<![\w-]){re.escape(runner)}(?: is|'s)?(?![\w-])", lambda x: "he is" if x.group() != runner else "he", now)

    made, caught = _steal_evidence(_MADE_IT, he), _steal_evidence(_CUT_DOWN, he)
    told, wrong = (made, caught) if m["safe"] else (caught, made)
    if wrong:
        problems.append(f'"{wrong[0].group()}" is wrong. {m["what"]}')
    if not told:
        problems.append(f"Make the result clear: {m['what']}")
    result_at = told[0].start() if told else 0
    other = {"second": "third|home", "third": "second|home"}[m["base"]]
    hit = re.search(rf"\b(?:steal(?:s|ing)?|stole|swipe[sd]?|stolen) (?:of )?(?:{other})\b", he)
    if hit:
        problems.append(f'"{hit.group()}" is wrong: he went for {m["base"]}.')
    for hit in re.finditer(rf"\bhis ({_ORD}) (?:steal|stolen base)\b", now):
        if _ordinal(hit.group(1)) < 10 and _ordinal(hit.group(1)) != m["steals_today"]:
            problems.append(f"{m['runner_last']} has {m['steals_today']} today.")
    swing = re.sub(r"\bgone\b", "going", now)  # a runner can be gone, too
    for pattern, _ in _ONLY:
        hit = next(iter(_claims(pattern, swing)), None)
        if hit and not re.match(r"[^.!?;]*\b(?:would|could|might|can|will)\b", swing[hit.end():]):
            problems.append(f'"{hit.group()}" is wrong: {m["batter_last"]} is still at bat.')
    if re.search(_PITCHED, now):
        problems.append("Do not say what the pitch was; it was not given.")
    if _claims(_SCORING, re.sub(_NOBODY, "", now)):
        problems.append("No run scored.")
    problems += _check_outs(now, m["outs_before"], m["outs_after"], result_at)
    if not m["half_over"] and re.search(_ENDED, now):
        problems.append("The inning is not over.")
    if not m["game_over"] and _claims(_OVER, now):
        problems.append("The game is not over.")

    # He was headed for that base even if he never got there.
    headed = list(m["bases_before"])
    headed["first second third".split().index(m["base"])] = m["runner"]
    seen = {**m, "outcome": "GIDP", "scored": [], "hit_location": None,
            "fielder": "C", "fielder_last": m["catcher_last"],
            "due": None if m["half_over"] else m["batter"], "bases_after": headed}
    for person in {normalize(n) for n in m["last_names"].values()} - {runner}:
        if re.search(rf"(?<![\w-]){re.escape(person)}(?:'s| is| was| gets)? (?:out|caught|thrown out|nabbed|cut down)\b(?! (?:the|it))", now):
            problems.append(f"{person.title()} was not put out.")
        if re.search(rf"(?<![\w-]){re.escape(person)} (?:{_STEALS})", now):
            problems.append(f"The runner was {m['runner_last']}, not {person.title()}.")
    problems += _check_next(now, seen, known)
    problems += _check_inning(t, m["inning"], m["half"], m["half_over"])
    problems += _check_bases(now, [m["bases_before"], m["bases_after"]])
    problems += _check_people(now, seen, known, result_at)
    problems += _check_score(now, m["teams"], None, m["score"], 0, m["game_over"])
    problems += _check_where(now, seen, known)
    problems += _check_history(t, m, known)
    return problems


def check(text: str, m: Moment, known: Known) -> List[str]:
    """Return what is wrong with ``text`` as a call of ``m``; empty means fine.

    ``known`` must have been given every moment so far, this one included.
    """
    t = normalize(text)
    if not t:
        return ["The call was empty."]
    problems: List[str] = []

    limit = {"routine": 55, "notable": 95, "big": 140}[m["weight"]]
    if m["kind"] in ("intro", "signoff"):
        limit = 190
    if len(t.split()) > limit:
        problems.append(f"Too long. Keep it under {limit} words.")
    if re.search(r"[*#\[\]{}<>]|^\(", text):
        problems.append("Use plain spoken words only, with no formatting or stage directions.")
    if re.search(_SIGNATURE, t):
        problems.append("That borrows a real announcer's signature call. Use your own words.")
    problems += _check_numbers(text, known)
    if re.search(_PITCH, t):
        problems.append("Do not name a pitch type or speed; none was given.")

    if m["kind"] == "intro":
        now = m.get("joining")
        if now:
            problems += _check_score(t, now["teams"], None, now["score"], 0, False)
            problems += _check_inning(t, now["inning"], now["half"], False)
            problems += _check_bases(t, [now["bases"]])
            problems += _check_next(t, {
                "due": now["batter"], "last_names": {now["batter"]: now["batter_last"]},
                "scored": [], "teams": now["teams"],
            }, known)
            if _check_outs(t, now["outs"], now["outs"], 0):
                problems.append(f"There are {now['outs']} outs.")
        return problems
    if re.search(_COUNT, t):
        problems.append("Do not give a ball-strike count or number of pitches; none was given.")
    if m["kind"] == "signoff":
        problems += _check_score(t, m["teams"], None, m["score"], 0, True, [m["hits"], m["errors"]])
        if not re.search(rf"\b{m['score'][0]}\b|\b{m['score'][1]}\b|{_NUM} to {_NUM}", t):
            problems.append("Give the final score.")
        return problems

    if m["kind"] == "steal":
        return list(dict.fromkeys(problems + _check_steal(t, m, known)))

    now = _present(t, m["inning"])
    if m["kind"] == "substitution":
        problems += _check_score(now, m["teams"], None, m["score"], 0, False)
        problems += _check_inning(t, m["inning"], m["half"], False)
        problems += _check_bases(now, [m["bases"]])
        if _check_outs(now, m["outs"], m["outs"], 0):
            problems.append(f"There are {m['outs']} outs.")
        if not _said(m["in_last"], t):
            problems.append(f"Name the new player, {m['in_last']}.")
        return problems

    outcome = m["outcome"]
    if not _said(m["batter_last"], t):
        problems.append(f"Name the batter, {m['batter_last']}.")
    result_at = _result_at(now, m)
    if result_at is None:
        problems.append(f"Make the result clear: {m['what']}")
        result_at = 0
    for pattern, allowed in _ONLY:
        hit = next(iter(_claims(pattern, now)), None)
        if hit and outcome not in allowed:
            problems.append(f'"{hit.group()}" is wrong. {m["what"]}')
    if re.search(r"\bsteals (?:second|third|home|another base)\b|\bis caught stealing\b", now):
        problems.append("Nobody tried to steal on this play.")

    if m["runs"]:
        if not re.search(_SCORING + "|" + _SCORED + "|" + _HR + rf"|\brun|\blead|\btie|\bahead|\bhome\b|all the way around|{_NUM} to {_NUM}|[a-z] {_NUM}, (?:[a-z]+ )+{_NUM}\b", now):
            problems.append(f"Say that {m['runs']} scored.")
        for said in re.finditer(r"\b(two|three|four)[- ]run (?:home run|homer|shot|blast|double|triple|single)|\b(two|three|four) runs? (?:score|come|in\b)", now):
            if _UNITS[said.group(1) or said.group(2)] != m["runs"]:
                problems.append(f"{m['runs']} scored on the play.")
        if "solo" in now and m["runs"] != 1:
            problems.append("It was not a solo home run.")
        if "grand slam" in now and m["runs"] != 4:
            problems.append("It was not a grand slam.")
        if re.search(r"\b(?:nobody|no one|no runs?) scores?\b", now):
            problems.append(f"{m['runs']} scored on the play.")
    elif _claims(_SCORING, re.sub(_NOBODY, "", now)):
        problems.append("No run scored on the play.")

    problems += _check_outs(now, m["outs_before"], m["outs_after"], result_at)
    if not m["half_over"] and not m["game_over"] and re.search(
            _ENDED, now):
        problems.append("The inning is not over.")
    if not m["game_over"] and _claims(_OVER, now):
        problems.append("The game is not over.")
    problems += _check_next(now, m, known)
    turned = _Teams(m["teams"])
    for i, team in enumerate(m["teams"]):
        if team == m["batting_team"] and re.search(
                rf"\b{turned.pattern(i)} (?:\w+ )?(?:turn(?:s|ed)?|pull(?:s|ed)? off) (?:two|(?:a|the) double play)", now):
            problems.append(f"{m['fielding_team']} turned it; {team} were batting.")

    problems += _check_inning(t, m["inning"], m["half"], m["half_over"])
    problems += _check_bases(now, [m["bases_before"], m["bases_after"]])
    problems += _check_people(now, m, known, result_at)
    problems += _check_score(now, m["teams"], m["score_before"], m["score_after"], result_at, m["game_over"])
    problems += _check_today(now, m)
    problems += _check_where(now, m, known)
    problems += _check_history(t, m, known)
    problems += _check_after(t, m)
    return list(dict.fromkeys(problems))
