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
CHECKER_VERSION = 11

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
    "STRIKEOUT_LOOKING": r"str(?:ike|ikes|uck|ikeout)|\br[iu]ngs? (?:him )?up|caught looking|frozen|looking",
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

# An attempted steal. Each result needs its own evidence and none of the other's. In
# these patterns the runner is "he", and "@" stands for the base he went for.
_TOOK = r"(?:steals|stole|swipes|swiped|pilfers|pilfered)"
_MADE_IT = (
    rf"\b{_TOOK}\b(?! (?:a (?:look|glance|peek)|the show))|\bstolen base\b(?! (?:attempt|try|threat))"
    r"|\b(?:has|he's|just|got it) (?:\w+ )?(?:stolen|pilfered|swiped)\b|\b(?:stolen|swiped) by he\b|\bon the steal\b|\b(?:clean|easy) steal\b"
    r"|\bthat's (?:a|another) steal\b|\b(?:has|with|gets|got) (?:his|a|another) (?:\w+ )?steal\b"
    r"|(?<!not )\bsafe(?:ly)?\b(?! (?:lead|distance))|(?<!throw is )(?<!ball is )(?<!right )\bin there\b|\b(?:he's|he is) in\b(?! (?:trouble|no man's|a rundown|between))"
    r"|\bmakes it\b|\bstanding (?:up|(?:on|at) @)\b|\bnot in time\b|\b(?:too|is) late\b|\b(?:no|nobody) throws?\b|\bdoesn't (?:even )?throw\b"
    r"|\b(?:beats?|ahead of) (?:it|(?:the|\w+'s) (?:throw|tag))\b|\b(?:under|around) the tag\b|\bhad no play\b"
    r"|\bhelps himself\b|\b(?:he|and) takes @\b|\bhe has (?:taken )?@\b|@(?: base)? is his\b|\bhe(?:'s| is)(?: now)? (?:on|at) @\b|\bup to @\b"
    r"|\b(?:runner|man) (?:now )?(?:on|at) @\b|\bnot out\b"
    r"|\b(?:can't|won't|couldn't|don't|didn't|doesn't|cannot|did not|never) (?:\w+ )?(?:get|catch|throw|nab|nail|cut) he\b")
_CUT_DOWN = (
    r"\bcaught (?:stealing|trying|by|at|in|out)\b|\b(?:is|he's|gets|got|was) caught\b|\bthrown out\b|\b(?:throws?|threw|cuts?|guns?|gunned|shoots?|tags?) he (?:out|down)\b"
    r"|\b(?:cuts?|guns?|gunned|shot|shoots?) down\b|\b(?:nabs?|nabbed|nails?|nailed|erases?|erased|wiped out|dead|goner|cooked)\b|\btag(?:ged|s) he\b|\btagged\b|\brubbed out\b"
    r"|(?<!can't )(?<!won't )(?<!couldn't )(?<!don't )(?<!didn't )(?<!did not )(?<!cannot )(?<!to )(?<!never )\b(?:gets?|got) he\b"
    r"|(?<!not )\bin (?:plenty of )?time\b|\bnot safe\b|\b(?:didn't|doesn't|did not|never) (?:quite )?ma[dk]e it\b|\bwon't (?:get|make) it\b|\bhung (?:out to dry|up)\b"
    r"|\b(?:throw|ball) (?:beats he|gets there first|is waiting)\b|\bpa(?:ys|id) for it\b|\bcosts he\b|\bend of he\b|\bumpire says no\b"
    r"|\bback (?:to|in) the (?:bench|dugout)\b|\bcaught he\b|\bhas he(?=[,.!;]|$| by\b)|\bout\b(?! (?:to|toward|of|there|on|in|front|here|loud|from|runs|he goes)\b)")
# "Out" and "caught" that are no news of the runner, blanked before looking for any.
_NOT_THE_RUNNER = (
    r"\b(?:no|nobody|no one|none|one|two|1|2)(?: (?:man|men|is|are))?[ -](?:outs?|down|away|gone)\b|\b(?:lights?|steps?|looks?|leads?|stretch(?:es)?) out\b"
    r"|\b(?:has|have|had) (?:thrown out|caught|nailed|cut down)\b(?! he)|\bcaught (?!he)(?:them|\w+) napping\b")
# "Will he be safe? Out!" "They try to throw him out": not news.
_NOT_YET = r"(?:\b(?:to(?! (?:first|second|third))|if|whether|would|could|might|will|may|can|almost|nearly|trying|hoping|looking|wants?|wanted)(?: [\w'-]+){0,2} $)"
# What a steal's facts leave out, so a call that says it has made it up.
_PITCHED = (r"\b(?:ball|strike) (?:one|two|three|four)\b|\b(?:one|two|three|\d) (?:balls?|strikes?)\b|\bpitch ?-?out\b|\bthe pitch is\b|\bstrikes? (?:on|him|he) "
            r"|\b(?:fastball|curve|curveball|slider|change-?up|breaking ball|sinker|knuckler|knuckleball|high and tight|full count)\b|\b(?:swings?|swung|swinging) (?:and|through|right)\b")
_AT_BAT = (r"(?:has |had |is |was |just )?(?:strikes?|struck|fans|fanned|whiffs|walks|walked|grounds|grounded|lines|lined|pops|popped|flies|flied|hits?|singles|singled|doubles|doubled"
           r"|triples|tripled|homers|homered|bunts|bunted|fouls|fouled|swings|swung|swinging|takes (?:a|one|ball|strike)|took (?:a|one|ball|strike)|drives|smashes|rips)\b")
_NOT_A_STEAL = (r"\b(?:picked|picks|pick|doubled) (?:\w+ )?off\b|\bpick-?off\b|\brun-?down\b|\bbalks?\b|\bwild pitch\b|\bpassed ball\b|\berrors?\b|\bdrop(?:s|ped)\b"
                r"|\b(?:gets?|got|gets|goes) (?:away(?! with)|by|past)\b|\boversl(?:ides|id) the bag\b|\boverthrow|\bhits? (?:him|he) in\b|\b(?:limping|injured|shaken up|new pitcher|leaves the game|bullpen|reliever)\b|\b(?:bobbles|bobbled|juggles|juggled|muffs)\b"
                r"|\b(?:throws?|throw goes|throw sails|threw|throws it|ball goes) (?:\w+ )?into (?:left|right|center)\b")
_A_RUN = (r"\b(?:a|the|another|one|two) (?:\w+ )?runs? (?:scores?|crosses)\b|\bruns? scores?\b|\bties? (?:it|the game|the score|things)\b|\btakes? the lead\b|\bgo(?:es)? ahead\b|\ba run is in\b")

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
_COUNT = r"\b(?:the (?:oh|one|two|three|[0-3])-(?:oh|one|two|[0-2])(?=\.\.\.| (?:pitch|delivery|offering))|(?:second|third|fourth|fifth|sixth) pitch\b(?! of the (?:game|day))|full count|payoff pitch|on (?:three|four|five|six|seven|eight|nine|ten|\d+) (?:straight )?pitches|first pitch\b|(?:two|three)-(?:and-)?(?:nothing|one|two) (?:pitch|count)|(?:oh|nothing)[- ]and[- ](?:one|two)|(?:one|two|three)[- ]and[- ](?:oh|nothing|one|two))\b"
_PITCH = r"\b(?:fastball|breaking ball|curveball|curve|slider|change-?up|knuckle(?:ball|r)|sinker|cutter|splitter|spitball|screwball|forkball|miles an hour|mph)\b"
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
    return [m for m in re.finditer(pattern, t) if not re.search(f"{_IF}|{_COUNTED}", t[:m.start()])
            and not re.match(r"(?: here| now| from \w+)? (?:could|would|might)\b", t[m.end():])]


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
        self.positions: Set[Tuple[str, str]] = set()  # (surname, "SS"), of the men who started
        self.sides: Dict[str, Set[int]] = {}  # surname -> 0 if he is with the away team, 1 if the home team
        self.stole: Set[str] = set()   # surnames of men who have stolen a base today
        self.nabbed: Set[str] = set()  # and of men caught at it
        for m in moments:
            self.add(m)

    def add(self, m: Moment) -> None:
        from .facts import render  # facts does not import this module

        owned_lines: List[Tuple[str, str]] = []  # (surname, text about them)
        if m["kind"] == "intro":
            for i, side in enumerate((m["cast"]["away"], m["cast"]["home"])):
                for who, line in side["people"]:
                    self.sides.setdefault(normalize(who), set()).add(i)
                    owned_lines.append((who, line))
                    if plays := re.search(r", ([A-Z0-9]{1,2});", line):
                        self.positions.add((normalize(who), plays.group(1)))
        elif m["kind"] == "substitution":
            owned_lines.append((m["in_last"], m["about"]))
            self.sides.setdefault(normalize(m["in_last"]), set()).add(m["teams"].index(m["team"]))
        elif m["kind"] == "steal":
            (self.stole if m["safe"] else self.nabbed).add(normalize(m["runner_last"]))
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


def under_way(batter: str) -> str:
    """Words that show the play has begun, in the present tense: "he singled" may
    be about his last time up. ``batter`` is a pattern for his name."""
    return (rf"\b(?:he|{batter})(?: then| just)? (?:hits(?! (?:\.?\d|for\b|left|right|third|cleanup))|lines|flies|lifts|grounds|bounces|rolls|chops|taps|pops|fouls|drives(?! in)"
            r"|rips|raps|slaps|lashes|strokes|smashes|smokes|slams|crushes|belts|lofts|loops|bloops|pokes|punches|pulls|sends|skies|bunts|swings"
            r"|singles|doubles|triples|homers|walks(?! (?:up|to|in|back|over|slowly|out|away)\b)|strikes)\b"
            r"|\bswings and\b|\bball four\b|\bstrike three\b|\bthere's a\b")


def _play_at(t: str, m: Moment) -> Optional[int]:
    """Where the result of this play is told. The setup may name one like it
    first: "Ruth singled, and that brings up Gehrig. He singles too"."""
    first = _result_at(t, m)
    begun = re.search(under_way(re.escape(normalize(m["batter_last"]))), t)
    if first is None or not begun or first >= begun.start():
        return first
    then = _result_at(" " * begun.start() + t[begun.start():], m)
    return first if then is None else then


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


def _check_where(t: str, m: Moment, known: Known, result_at: int = 0) -> List[str]:
    """Location and fielder may be named only if given, and must agree."""
    problems = []
    location, fielder = m["hit_location"], m["fielder"]
    for hit in re.finditer(_LOCATION, t):
        third = m.get("coming_up", [])[2:]
        if hit.end() <= result_at and "the hole" in hit.group() and third and re.search(
                rf"(?<![\w-]){re.escape(normalize(m['last_names'].get(third[0], third[0])))},?(?: is)?(?: in)? ?$", t[:hit.start()]):
            continue  # in line to bat
        if not location:
            problems.append(f'The hit location is not known, so drop "{hit.group()}".')
        elif not _areas(hit.group()) <= _areas(location) | ({"corner"} if "line" in location else set()):
            problems.append(f'"{hit.group()}" is wrong: the ball went to {location}.')
    if re.search(r"\bpulls? (?:it|one|that)\b(?! in\b)|\bpulled\b|opposite[- ]field|the other way", t):
        problems.append("Do not say the ball was pulled or hit the other way.")

    # "Hoyt throws... Ruth grounds to short": that throw is the pitch.
    pitcher, batter = (re.escape(normalize(m[k])) for k in ("pitcher_last", "batter_last"))
    t = re.sub(rf"\b{pitcher} (?:\w+ (?:and )?){{0,2}}throws(?=[.,]| and\b| to (?:the plate|him|{batter})\b)",
               lambda at: " " * len(at.group()) if at.end() <= result_at else at.group(), t)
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
        man = normalize(m["batter_last"])  # "Reese, the veteran shortstop, steps in"
        if hit.end() <= result_at and re.search(rf"\b{re.escape(man)}, (?:the|their|a|an|his) (?:[\w-]+ ){{0,3}}$", t[:hit.start()]) and any(
                re.fullmatch(_POSITION.get(spot, "$^"), hit.group().removeprefix("to ")) for who, spot in known.positions if who == man):
            continue
        if not re.search(fine, hit.group()):
            given = f"The fielder was {fielder}" if fielder else "The fielder is not known"
            problems.append(f'{given}, so drop "{hit.group()}".')
    return problems


def _check_next(t: str, m: Moment, known: Known, result_at: int = 0) -> List[str]:
    """"That brings up Ruth" must name the man the facts say is due up, or, when
    it is said before the result, the man at bat."""
    due = m.get("due")
    if result_at and (problems := _check_pitcher(t[:result_at], m, known) or _check_order(t[:result_at], m, known)):
        return problems
    if result_at and (problems := _check_leadoff(t[:result_at], m, known) + _check_on_deck(t[:result_at], m, known)):
        return problems[:1]
    at = 0  # where the sentence starts
    for sentence in re.split(r"(?<=[^\d])[.!?;](?=\s|$)", t):
        start, at = at, at + len(sentence) + 1
        cues = _claims(_NEXT, sentence)
        early = [c for c in cues if start + c.start() < result_at]
        for cue in early:
            if problem := _wrong_man_up(cue, sentence, t[:start + cue.start()], m, known, result_at - start):
                return [problem]
        cues = [c for c in cues if c not in early]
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


def _players_in(t: str, m: Moment, known: Known, due: Iterable[str] = ()) -> List[Tuple[int, int, str]]:
    """(start, end, surname) of each player named in ``t``, in order, but not the
    pitcher, who is only ever faced."""
    people = known.people | {normalize(n) for n in m["last_names"].values()} | {normalize(m["batter_last"])}
    people -= {normalize(m.get("pitcher_last") or "")} - {normalize(m["batter_last"]), *due}
    return sorted((hit.start(), hit.end(), p) for p in people
                  for hit in re.finditer(rf"(?<![\w-]){re.escape(p)}(?![\w-])", t))


# What brings in a list of hitters: "due up", "Ruth and Gehrig to follow".
_IN_ORDER = _NEXT + r"|\bto follow\b|\bfollow(?:s|ed by|ing)?\b|\bthen\b|\bbehind (?:him|them)\b|\bafter (?:him|that)\b|\bto come\b|\bwill (?:bat|hit)\b|\bscheduled\b|\blead(?:s|ing)? off\b|\bup first\b"


def _hitters_listed(sentence: str, m: Moment, known: Known) -> List[str]:
    """The hitters a sentence lists as coming up in this new half-inning, if it does."""
    if not m.get("first_of_half") or not m.get("coming_up"):
        return []
    clubs = [re.sub(r"^\d{4} ", "", normalize(team)).split() for team in m["teams"]]
    for name in sorted((" ".join(words[i:]) for words in clubs for i in range(len(words))), key=len, reverse=True):
        # Bill White is not in "Chicago White Sox"
        sentence = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", lambda at: "-" * len(at.group()), sentence)
    due = [normalize(m["last_names"].get(p, p)) for p in m["coming_up"]]
    players = []
    for player in _players_in(sentence, m, known, due):
        if players and (player[0] < players[-1][1] or sentence[players[-1][1]:player[0]] == " "):
            if player[1] <= players[-1][1]:
                continue
            players.pop()  # "Van Slyke" is not Slyke, nor "Frank Thomas" Frank
        players.append(player)

    rows: List[List[Tuple[int, int, str]]] = []  # men named one after another
    for player in players:
        if player[2] not in due and (re.match(r" (?:was|made|\w+ed)\b", sentence[player[1]:])
                                     or re.search(r"\b(?:got|retired|walked|fanned|struck out) $", sentence[:player[0]])):
            continue  # "Koenig ended the last inning, so it's Combs"
        between = sentence[rows[-1][-1][1]:player[0]] if rows else ""
        if rows and re.fullmatch(r"(?:,|,? and|,? then|,? and then) (?:\w+ )?", between):
            rows[-1].append(player)
        else:
            rows.append([player])
    batting = m["teams"].index(m["batting_team"])
    names = list(dict.fromkeys(
        who for row in rows for start, _, who in row
        if len(row) > 1 or who in due or batting in known.sides.get(who, {batting})
        or re.search(r"\b(?:then|followed by) (?:\w+ )?$", sentence[:start])))  # "Hodges leads off, and Ruth is in right"
    if len(names) < 2 or not (any(len(row) > 2 for row in rows) or re.search(_IN_ORDER, sentence)):
        return []
    batter = due[0]
    if batter in names[1:]:  # "with Ruth and Gehrig to follow, Combs leads off"
        first = next(start for start, _, who in players if who == batter)
        if re.search(r"\b(?:on deck|in the hole|to follow|waits?|waiting|behind)\b", sentence[:first]):
            at = names.index(batter)
            names = [batter, *names[:at], *names[at + 1:]]
    pitcher = normalize(m.get("pitcher_last") or "")
    if pitcher in names and pitcher != batter and not _in_order(names, due) and not any(
            len(row) > 1 and pitcher in (who for _, _, who in row) for row in rows):
        names.remove(pitcher)  # he shares his name with a hitter who is due, and is spoken of alone
    return names


def _in_order(names: List[str], due: List[str]) -> bool:
    return any(names == due[i:i + len(names)] for i in range(len(due)))


def _check_pitcher(t: str, m: Moment, known: Known) -> List[str]:
    """"Hoyt delivers" must name the man who is pitching."""
    for who in known.people - {normalize(m.get("pitcher_last") or "")}:
        if re.search(rf"(?<![\w-]){re.escape(who)} (?:delivers|deals|winds|rocks|goes into (?:his|the) wind-?up)\b", t):
            return [f"{m['pitcher']} is pitching."]
        if who != normalize(m["batter_last"]) and re.search(rf"\bpitch(?:es)? to {re.escape(who)}(?![\w-])", t):
            return [f"{m['batter']} is the man at bat."]
    return []


def _check_order(t: str, m: Moment, known: Known) -> List[str]:
    """The hitters named to open a half-inning are the ones due up, in order."""
    due = [normalize(m["last_names"].get(p, p)) for p in m.get("coming_up", [])]
    so_far = ""
    for sentence in re.split(r"(?<=[^\d])[.!?;](?=\s|$)", t):
        so_far += sentence
        listed = _hitters_listed(sentence, m, known)
        if listed and (not _in_order(listed, due) or not _said(m["batter_last"], so_far)):
            return [f"The hitters due up are {', '.join(m['coming_up'])}, in that order."]
    return []


def _wrong_man_up(cue: "re.Match", sentence: str, before: str, m: Moment, known: Known, setup: int) -> Optional[str]:
    """What is wrong with one "here comes", "on deck" or the like, said before the
    result. ``before`` is all of the call up to it, and the first ``setup`` letters
    of ``sentence`` come before the result."""
    if _hitters_listed(sentence[:setup], m, known):
        return None  # judged by _check_order
    pitcher = normalize(m.get("pitcher_last") or "")
    if pitcher and re.search(rf"(?<![\w-]){re.escape(pitcher)} $", before) and cue.group() == "comes to the plate":
        return None  # with the pitch
    batter, due = normalize(m["batter_last"]), m.get("due")
    due_last = normalize(m["last_names"].get(due, due)) if due else None
    said = cue.group()
    players = _players_in(sentence, m, known)
    earlier = [p for p in players if p[1] <= cue.start()]
    later = [p for p in players if p[0] >= cue.end()]
    # "Here comes Ruth", but "Ruth is next".
    if re.match(r"brings?|here|next", said):
        who = later[:1] or earlier[-1:]
    else:
        who = earlier[-1:] or later[:1]
    name = who[0][2] if who else None
    behind = re.match(r"[^.!?,;]*\b(?:behind|after)\b", sentence[cue.end():])
    if said == "on deck" or said == "due up" and behind:
        if name is None:
            return None
        if due is None:
            return "Do not say who bats next; it was not given."
        return None if name == due_last or any(p[2] == due_last for p in who + later[:1]) else f"{due} bats next."
    if name is None:
        if m.get("first_of_half") and (teams := _Teams(m["teams"]).mentions(sentence)):
            up = [i for start, _, i in teams if start < cue.start()][-1:] or [teams[0][2]]
            return None if m["teams"][up[0]] == m["batting_team"] else f"{m['batting_team']} are batting."
        if "here come" in said or re.search(r"\bhe(?:'s)? $", before):
            return None  # "here comes trouble", "he comes to the plate"
        return f"{m['batter']} is the man at bat."
    if name == batter:
        return None
    if "next" in said and name == due_last and _said(batter, before):
        return None  # "Here's Gehrig. Meusel is next."
    if "here come" in said and name in {normalize(m["last_names"].get(p, p)) for p in m["scored"]}:
        return None
    return f"{m['batter']} is the man at bat."


def _check_leadoff(t: str, m: Moment, known: Known) -> List[str]:
    """A new half-inning is opened by the man at bat, for the team that bats."""
    if not m.get("first_of_half"):
        return []
    for start, end, i in _Teams(m["teams"]).mentions(t):
        if m["teams"][i] != m["batting_team"] and re.match(r" (?:(?:are|now|will) )*(?:com(?:e|es|ing) (?:up|to bat)|batting|bat)\b", t[end:]):
            return [f"{m['batting_team']} are batting."]
        hitters = "|".join(re.escape(normalize(m["last_names"].get(p, p))) for p in m.get("coming_up", [])) or "$^"
        if m["teams"][i] != m["batting_team"] and (
                re.search(rf"\b(?:(?:due|coming) up|{hitters}),? for (?:the )?$", t[:start])
                or re.match(rf" (?:will )?(?:sends?|have|has|brings?) (?:up )?(?:\w+ )?(?:{hitters})\b", t[end:])):
            return [f"{m['batting_team']} are batting."]
    batter = normalize(m["batter_last"])
    opens = r",? (?:who )?(?:is |will be |to )?(?:leads? (?:it |things |them )?off|leading (?:it |things |them )?off|up first|first up|the leadoff man)\b"
    for _, end, who in _players_in(t, m, known):
        if who != batter and re.match(opens, t[end:]):
            return [f"{m['batter']} leads off."]
    return []


def _check_on_deck(t: str, m: Moment, known: Known) -> List[str]:
    """"Here's Ruth, with Gehrig to follow": only the man who is due up follows."""
    due = m.get("due")
    for start, end, who in _players_in(t, m, known):
        if re.search(r"(?:,|\bwith|\band) $", t[:start]) and re.match(r" (?:next|to follow|on deck)(?=[,.!]|$)", t[end:]):
            fine = {normalize(m["last_names"].get(p, p)) for p in (due, *m.get("coming_up", [])) if p}  # for their order, see _check_order
            if who in fine | {normalize(m["batter_last"])}:
                continue
            if due is None:
                return ["Do not say who bats next; it was not given."]
            return [f"{due} bats next."]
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
        if _ordinal(hit.group(1)) == was[0] + 1 and re.search(r"\b(?:looking|searching|hunting|waiting) for $", t[:hit.start()]):
            continue
        if _ordinal(hit.group(1)) != hits:
            return [f"{m['batter_last']} has {hits} hits today."]
    return []


def _blank(pattern: str, t: str) -> str:
    """``t`` with each match turned to spaces, so that places stay put."""
    return re.sub(pattern, lambda x: " " * len(x.group()), t)


def _evidence_of(pattern: str, t: str) -> List["re.Match"]:
    """Matches that say it happened: not a question, a hope or a memory."""
    return [m for m in re.finditer(pattern, t)
            if not re.search(_NOT_YET, t[:m.start()]) and not re.match(r"[^.!,;]*\?", t[m.end():])]


def _supposed(t: str, start: int, end: int) -> bool:
    """Whether the words from ``start`` to ``end`` are only a "would" or a "might"."""
    return bool(re.search(r"\b(?:would|could|might|may|if|next)\b[^.!?,;]*$", t[:start])
                or re.match(r"[^.!?;]*\b(?:would|could|might|can|will)\b", t[end:]))


def _wished(t: str, start: int, end: int) -> bool:
    """The same, with what somebody wants or did not do."""
    return bool(re.search(_IF, t[:start])) or _supposed(t, start, end)


def _last_named(t: str, names: Set[str]) -> Optional[str]:
    """The last man named in ``t`` who could be the one it goes on about, first
    looking no further back than the sentence."""
    alone = r"(?<![\w-])(?<!with )(?<!for )(?<!to )(?<!on )(?<!off )(?<!by )(?<!from )(?<!behind )"
    for part in (re.split(r"[.!?]", t)[-1], t):
        found = [(hit.start(), name) for name in names
                 for hit in re.finditer(rf"{alone}{re.escape(name)}(?![\w-])(?!'s)", part)]
        if found:
            return max(found)[1]
    return None


def _check_steal_bases(t: str, m: Moment, runner: str, told_at: int) -> List[str]:
    """He went from one base to the next. Nobody else moved and nobody came home."""
    problems = []
    start, goal = ("first", "second") if m["base"] == "second" else ("second", "third")
    others = {base: normalize(m["last_names"].get(who, who)) for base, who in
              zip(("first", "second", "third"), m["bases_before"]) if who and base != start}
    wrong = f'he went from {start} to {goal}.'
    for hit in re.finditer(r"\b(first|second|third)\b(?! (?:out|inning|time|steal|stolen|baseman|base (?:of|today)|of|in the))", t):
        base = hit.group(1)
        if base == goal or _supposed(t, hit.start(), hit.end()):
            continue
        clause = re.split(r"[.!?;,]|\b(?:and|but|while|as|because)\b", t[:hit.start()])[-1]
        if base == start:
            if re.search(r"\b(?:out|caught|safe|tagged|nailed|nabbed|cut down|steals?|stole|stealing|swipes|swiped)\b(?: \w+){0,3} $", clause) \
                    or re.search(r"\b(?:goes|moves|slides|advances|back|scoots) (?:in)?to $", clause):
                problems.append(f'"{clause.strip()} {base}" is wrong: {wrong}')
        elif base not in others:
            problems.append(f'"{base}" is wrong: {wrong}')
        elif others[base] not in clause and re.search(rf"(?<![\w-])(?:he|{re.escape(runner)})(?![\w-])", clause) or re.search(
                r"\b(?:steals?|stole|goes|moves|on) (?:on )?(?:to )?$", clause) and others[base] not in clause and "runner" not in clause and "man" not in clause:
            problems.append(f'"{clause.strip()} {base}" is wrong: {wrong}')
    on_base = {runner, *others.values()}
    for hit in re.finditer(r"\b(?:home|the plate)\b(?! (?:run|team|crowd|town|field|fans|side|half))", t):
        if _supposed(t, hit.start(), hit.end()):
            continue
        clause = re.split(r"[.!?;,]", t[:hit.start()])[-1]
        moving = re.search(r"\b(?:steals?|stole|comes?|goes|trots|walks|races|slides|scoots|scampers|dashes|breaks|across|out at|caught|safe|safely) (?:\w+ ){0,3}$", clause)
        batter = r"\b(?:batter|tying run|go-ahead run|" + re.escape(normalize(m["batter_last"])) + r")\b"
        if moving and not re.search(batter, clause) and _last_named(
                t[:hit.start()], on_base | {normalize(m["pitcher_last"])}) in on_base:
            problems.append("Nobody came home on the play.")
    # Once it has been told, only the men who are left are on base.
    left = [m["bases_after"]] if not m["half_over"] else [m["bases_before"], m["bases_after"]]
    problems += _check_bases(t[:told_at], [m["bases_before"], m["bases_after"]]) + _check_bases(t[told_at:], left)
    for hit in re.finditer(r"\bfirst and (second|third)\b|\bsecond and third\b", t[told_at:]):
        want = {"first", hit.group(1)} if hit.group(1) else {"second", "third"}
        if not any({b for b, who in zip(("first", "second", "third"), bases) if who} == want for bases in left):
            problems.append(f'"{hit.group()}" is wrong: those are not the bases taken now.')
    if re.search(r"\bload(?:s|ed|ing)? (?:up )?the bases\b|\bbases (?:\w+ ){1,2}(?:loaded|full|jammed)\b", t):
        problems.append("The bases are not loaded.")
    if re.search(r"\bnobody else (?:is )?on\b|\b(?:first|second|third) (?:base )?(?:only|alone)\b|\bthe only (?:man|runner)\b", t) and others:
        problems.append("There is another man on base.")
    return problems


def _check_steal_counts(t: str, m: Moment, told_at: int) -> List[str]:
    """Outs, the end of the inning, and how many he has stolen."""
    problems = []
    before, after = m["outs_before"], m["outs_after"]
    outs = f"There were {before} outs before the play and {after} after."
    for hit in re.finditer(r"\b(no|nobody|no one|none|one|two|three|1|2|3)(?: (?:man|men|is|are))?[ -](?:outs?|away|down|gone)\b(?! (?:on|from|becomes|the line))", t):
        said = 0 if hit.group(1) in ("no", "nobody", "no one", "none") else _value(hit.group(1))
        if said != after and not (said == before and hit.start() < told_at):
            problems.append(outs)
    for hit in _claims(r"\b(first|second|third|last|final) out\b", t):
        last = m["game_over"] if re.match(r" of the (?:ball ?)?game", t[hit.end():]) else m["half_over"]
        right = last if hit.group(1) in ("last", "final") else _ordinal(hit.group(1)) == after
        if m["safe"] or not right:
            problems.append(outs)
    ends = list(re.finditer(rf"\b(?:ends?|ending|closes?|finishes|over in|done in|go(?:es)? to|on to|out of) the ({_ORD}|inning|side|half|threat|rally|game)\b", t))
    if m["half_over"] and re.search(r"\b(?:inning|rally|side) (?:goes|rolls|is still) (?:on|alive)\b|\bstill (?:alive|batting|at bat|at the plate)\b", t):
        problems.append("The inning is over.")
    if not any(m["bases_after"]) and re.search(r"\bstill (?:have|has|with) (?:a |one )?(?:man|runner|somebody)\b", t[told_at:]):
        problems.append("Nobody is on base now.")
    if not m["half_over"] and re.search(r"\bbrings? the [\w ]+ to bat\b", t):
        problems.append("The inning is not over.")
    if not m["half_over"] and (re.search(_ENDED, t) or any(
            not re.search(_IF, t[:hit.start()]) or re.search(r"\bto $", t[:hit.start()]) for hit in ends)):
        problems.append("The inning is not over.")
    for hit in ends:
        if m["half_over"] and hit.group(1)[0:4] not in ("inni", "side", "half", "thre", "rall", "game") \
                and _ordinal(hit.group(1)) not in (m["inning"], m["inning"] + 1 if hit.group().startswith(("go", "on")) else m["inning"]):
            problems.append(f"This is inning {m['inning']}.")
    if not m["game_over"] and _claims(_OVER, t):
        problems.append("The game is not over.")
    if re.search(r"\bextra innings\b|\bto extras\b", t) and (m["game_over"] or m["inning"] < 9):
        problems.append("This game is not going to extra innings.")
    if re.search(r"\b(?:first|only|last) (?:time|man|runner|player|one)\b|\ball (?:year|season)\b", t):
        problems.append("Do not say how often it happens; it was not given.")

    # Which run is which: with a side two behind, the second man home ties it.
    side = m["teams"].index(m["batting_team"])
    behind = m["score"][1 - side] - m["score"][side]
    on = sum(map(bool, m["bases_after"] if m["safe"] else m["bases_before"]))
    for hit in re.finditer(r"\b(tying|go-ahead|lead|winning) run\b", t):
        needed = behind + (hit.group(1) != "tying")
        near = re.split(r"[.!?;]", t[hit.end():])[0]
        up = bool(re.search(r"\b(?:plate|bat|up)\b", near))
        if not (needed == on + 1 if up else 1 <= needed <= on):
            problems.append(f'"{hit.group()}" is wrong: the score is {m["score"][0]} to {m["score"][1]}.')

    who = m["runner_last"]
    of_day = r"(?:today|tonight|this (?:afternoon|evening)|of the (?:day|game|afternoon|night|evening))"
    for hit in re.finditer(rf"\b({_ORD}|{_NUM})(?: [\w'-]+){{0,4}}? {of_day}\b(?!'s)|\b({_NUM}) (?:stolen bases?|steals?)\b|\bhis ({_ORD}) (?:steal|stolen base)\b", t):
        word = next(filter(None, hit.groups()))
        said = _ordinal(word) if re.fullmatch(_ORD, word) else _value(word)
        sentence = re.split(r"[.!?]", t[:hit.start()])[-1] + hit.group()
        if not re.search(r"\bst(?:eals?|ole|olen)\b", sentence) or not m["safe"] or said != m["steals_today"] or re.search(r"\b(?:have|team|club|both)\b", sentence):
            problems.append(f"{who} has {m['steals_today']} stolen bases today, and no other count was given.")
    if re.search(rf"\b{_NUM} for {_NUM}\b|\brecord\b", t):
        problems.append("Do not give a record or a success rate; none was given.")
    return problems


def _check_steal(text: str, t: str, m: Moment, known: Known) -> List[str]:
    """An attempted steal: who, which base, and whether he made it. The facts are
    few, so anything said beyond them is refused rather than let through."""
    problems = []
    runner, batter = normalize(m["runner_last"]), normalize(m["batter_last"])
    battery = {normalize(m["pitcher_last"]), normalize(m["catcher_last"])}
    given = {normalize(n) for n in m["last_names"].values()} | battery | {runner, batter}
    if not _said(runner, t):
        problems.append(f"Name the runner, {m['runner_last']}.")
    now = _present(t, m["inning"])
    now = _blank(r"\b(?:comes|came|coming|is) up (?:and )?(?:firing|throwing|gunning)\b", now)

    def as_he(words: str) -> str:
        words = re.sub(rf"(?<![\w-]){re.escape(runner)}(?: is|'s)(?= (?:\w+ly |now |just )?(?:\w+ed|\w+en|\w+ing|out|safe|in|on|at|off|caught|cut|shot|dead|a|not|there|back|up|gone)\b)", "he is", words)
        return re.sub(rf"(?<![\w-])(?:{re.escape(runner)}|him)(?![\w-])", "he", words)

    def evidence(pattern: str) -> List["re.Match"]:
        return _evidence_of(pattern.replace("@", m["base"]), _blank(_NOT_THE_RUNNER, as_he(now)))

    made, caught = evidence(_MADE_IT), evidence(_CUT_DOWN)
    if m["base"] == "second":  # a man who starts on second is there already
        made += [hit for hit in evidence(r"\b(?:has|have|with|now) (?:\w+ )?(?:a )?(?:man|runner|company) in scoring position\b")]
    told, wrong = (made, caught) if m["safe"] else (caught, made)
    if wrong:
        problems.append(f'"{wrong[0].group()}" is wrong. {m["what"]}')
    if not told:
        problems.append(f"Make the result clear: {m['what']}")
    if told and re.search(r"\b(?:no|wait|not so fast)(?:,|!|\.\.\.)|\bcalled back\b|\bumpire says\b", as_he(now)[told[0].end():]):
        problems.append("Do not take the result back.")
    # The same place in ``now``, where the runner still has his name.
    he_at = told[0].end() if told else 0
    told_at = next((i for i in range(len(now) + 1) if len(as_he(now[:i])) >= he_at), len(now)) if told else 0

    # Somebody else's steal, told with the runner's name in it.
    strangers = given - battery - {runner}
    for pattern in (_MADE_IT, _CUT_DOWN):
        for hit in _evidence_of(pattern.replace("@", m["base"]), _blank(_NOT_THE_RUNNER, re.sub(r"\bhim\b", "he ", now))):
            if re.match(r"(?:runner|man)\b|on the steal|not |(?:no|nobody|doesn't)\b", hit.group()):
                continue
            who = _last_named(now[:hit.start()], given)
            if who in strangers:
                problems.append(f"The runner was {m['runner_last']}, not {who.title()}.")
    for person in given - {runner}:
        if re.search(rf"(?<![\w-]){re.escape(person)}(?: is|'s)? (?:{_TOOK}|takes off|breaks for|running|off for|goes for)\b", now):
            problems.append(f"The runner was {m['runner_last']}, not {person.title()}.")
    for person in known.people - given:
        if _said(person, now) and re.search(rf"(?<![\w-]){re.escape(person)}(?![\w-])", _plain(text), re.I) \
                and re.search(rf"(?<![\w-]){re.escape(person.title())}(?![\w-])", _plain(text)):
            problems.append(f"Leave out {person.title()}; he is not in the facts of this play.")

    # The plate appearance is not over, and nothing is known of the pitch.
    still = f"{m['batter_last']} is still at bat."
    for hit in re.finditer(rf"(?<![\w-]){re.escape(batter)}(?:,)? {_AT_BAT}", now):
        if not _wished(now, hit.start(), hit.end()):
            problems.append(f'"{hit.group()}" is wrong: {still}')
    swing = re.sub(r"\bgone\b", "going", now)  # a runner can be gone, too
    for pattern, _ in _ONLY:
        hit = next(iter(_claims(pattern, swing)), None)
        if hit and not _wished(swing, hit.start(), hit.end()):
            problems.append(f'"{hit.group()}" is wrong: {still}')
    if re.search(rf"\b(?:walk|single|double|triple|homer|hit) (?:to|for|by|from) {re.escape(batter)}\b(?! (?:would|could|might))|(?<![\w-]){re.escape(batter)}\b[^.!?,;]* (?:called out|on strikes)\b", now) and not re.search(r"\b(?:would|could|might|with a|a base) ", now):
        problems.append(still)
    if re.search(rf"\b(?:walks|walked|strikes out|struck out|fans|fanned|hits|plunks|retires|gets|got) {re.escape(batter)}\b", now):
        problems.append(still)
    if re.search(_PITCHED, now):
        problems.append("Do not say what the pitch was; it was not given.")
    if not m["half_over"]:
        for person in (known.people | given) - {batter} - battery:
            if re.search(rf"(?<![\w-]){re.escape(person)} (?:comes to bat|comes up|steps (?:in|up)|is (?:up|at bat|batting)|digs in|at bat)\b|\bup (?:steps|comes) {re.escape(person)}\b", now):
                problems.append(still)
    if _claims(_NOT_A_STEAL, now):
        problems.append(f"It was a plain steal, and nothing else happened. {m['what']}")
    scoring = _blank(_NOBODY, now)
    if any(not _wished(scoring, hit.start(), hit.end()) for hit in _claims(f"{_SCORING}|{_A_RUN}", scoring)):
        problems.append("No run scored.")
    problems += _check_steal_bases(now, m, runner, told_at)
    problems += _check_steal_counts(now, m, told_at)

    # He was headed for that base even if he never got there.
    headed = list(m["bases_before"])
    headed["first second third".split().index(m["base"])] = m["runner"]
    seen = {**m, "outcome": "GIDP", "scored": [], "hit_location": None,
            "fielder": "C", "fielder_last": m["catcher_last"],
            "due": None if m["half_over"] else m["batter"], "bases_after": headed}
    for person in given - {runner}:
        if re.search(rf"(?<![\w-]){re.escape(person)}(?:'s| is| was| gets)? (?:out|caught|thrown out|nabbed|cut down)\b(?! (?:the|it))", now):
            problems.append(f"{person.title()} was not put out.")
    fielding = _Teams(m["teams"]).pattern(m["teams"].index(m["fielding_team"]))
    if re.search(rf"\b(?:steals?|stolen base|second|third)(?: base)? for (?:the )?(?:{fielding})", now):
        problems.append(f"{m['runner_last']} plays for the {m['batting_team']}.")
    problems += _check_next(now, seen, known, told_at)
    problems += _check_inning(t, m["inning"], m["half"], m["half_over"])
    problems += _check_people(now, seen, known, told_at)
    could_be = re.sub(r"[^.!?;,]*\b(?:would|could|might) (?:make|tie|put|bring|score)\b[^.!?;]*", "", now)
    problems += _check_score(could_be, m["teams"], None, m["score"], 0, m["game_over"])
    problems += _check_where(now, seen, known)
    problems += _check_history(t, m, known)
    return problems


def _plain(text: str) -> str:
    """``text`` without accents, in its own capitals."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def _check_no_steal(t: str, now: str, known: Known) -> List[str]:
    """An ordinary play has no steal in it. One tried earlier may be recalled, but
    only in the past tense and with the name of a man who tried it."""
    problems = []
    base = r"(?:second|third|home|another base|the base)"
    for hit in re.finditer(
            rf"\b(?P<now>(?:steals|swipes|pilfers) {base}\b|there goes the runner\b|(?:is|gets) (?:caught|thrown out|nailed) (?:stealing|trying to steal)\b)"
            rf"|\b(?P<made>(?:stole|swiped|pilfered) {base}\b|stolen base\b(?! (?:threat|leader|king|champion))|double steal\b)"
            r"|\b(?P<out>(?:caught|thrown out|nailed|cut down|nabbed) (?:stealing|trying to steal)\b)", now):
        lead = now[:hit.start()]
        if re.search(r"\b(?:who|never|nobody|no one|to|could|would|might|can|if|when he)(?: \w+)? $", lead) or re.match(r"[^.!?]* (?:as well as|better than|for a living)", now[hit.end():]):
            continue
        men = known.stole if hit.group("made") else known.nabbed if hit.group("out") else set()
        sentence = re.split(r"[.!?]", lead)[-1] + hit.group() + re.split(r"[.!?]", now[hit.end():])[0]
        if hit.group("made") and re.search(r"\bon the pitch\b|\bdouble steal\b", sentence) or not any(_said(who, sentence) for who in men):
            problems.append("Nobody tried to steal on this play.")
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
    elif m.get("first_of_half"):
        limit += 15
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
        return list(dict.fromkeys(problems + _check_steal(text, t, m, known)))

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
    result_at = _play_at(now, m)
    if result_at is None:
        problems.append(f"Make the result clear: {m['what']}")
        result_at = 0
    for pattern, allowed in _ONLY:
        hit = next(iter(_claims(pattern, now)), None)
        if hit and outcome not in allowed:
            problems.append(f'"{hit.group()}" is wrong. {m["what"]}')
    problems += _check_no_steal(t, now, known)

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
    problems += _check_next(now, m, known, result_at)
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
    problems += _check_where(now, m, known, result_at)
    problems += _check_history(t, m, known)
    problems += _check_after(t, m)
    return list(dict.fromkeys(problems))
