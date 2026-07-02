"""learn/ — LEARNED PER-OPERATOR NAMING KNOWLEDGE.

Operators name their routers consistently inside their own domain, but every
operator invents its own convention. This package learns those conventions
from the corpus:

    rules.py      one geo rule per operator: "the place hint lives in the
                  part this regex captures and is of this type". Proposed by
                  the algorithmic miner or an LLM, ALWAYS validated against
                  anchored hosts before being stored. The model proposes;
                  the data decides.
    templates.py  the SHAPE of each operator's names (digits -> '#'), e.g.
                  "ae-#-#.ear#.amsterdam#" — pure structure, no anchors
                  needed. Feeds the `operator` card and gives LLM proposers
                  cheap context.
    llm.py        the proposers: Claude (Anthropic API) and a local model
                  via Ollama (free, offline). Both emit the same shape and
                  go through the same validation.
"""
