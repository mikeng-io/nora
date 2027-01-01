---
class: research
subject: what the parts of Nora are called elsewhere, and the closest works under those names
owns:
  - foreign name: "the word another field uses for a problem or a mechanism that Nora has too"
links:
  - {to: docs/research/README.md, rel: uses}
  - {to: docs/design/cognition/README.md, rel: uses}
---

# Names elsewhere

What Nora does has mostly been met before, under another name. Each row is a way in for the next
search, never a claim that the two are the same. A [discovery](README.md#discovery) reads this page
first and adds to it. A lesson here is what the authors say about their own system; it
is a reason to look at ours and no proof about it.

| ours | called elsewhere | closest works | what they learned |
|---|---|---|---|
| [finding in the graph](../design/cognition/retrieval.md): begin with what matches, follow the links | spreading activation (psychology), personalised PageRank (graph search), pearl growing (libraries) | [HippoRAG](https://arxiv.org/abs/2405.14831), [SYNAPSE](https://arxiv.org/abs/2601.02744), [GAAMA](https://arxiv.org/abs/2603.27910), [HeLa-Mem](https://arxiv.org/abs/2604.16839) | in talk, the speakers become hubs that are linked to nearly everything, and following links through them says little |
| [lessons](../design/cognition/learning.md) that are judged by what came of them | credit assignment (learning), confounding by indication (medicine), case-base maintenance (reasoning from cases) | [Reflexion](https://arxiv.org/abs/2303.11366), [randomised curation of an agent's playbook](https://arxiv.org/abs/2610.18427) | leaving lessons out at random shows which ones help; the agent's own judgement of its lessons did no better than having none |
| noticing that somebody went quiet | "is the customer still alive", buy till you die (marketing), going dark (shipping), inactivity monitoring (care) | [customers without a contract](https://faculty.wharton.upenn.edu/wp-content/uploads/2012/04/Fader_et_al_mksc_10.pdf) | a long pause and an end look the same; each one's own history gives a likelihood, not a yes or no |
| [intentions](../design/cognition/graph.md) that close on a condition | goals of achievement and of maintenance, belief-desire-intention (agents), prospective memory (psychology) | [the life of a goal](https://www.sri.com/publication/artificial-intelligence-pubs/an-operational-semantics-for-the-goal-life-cycle-in-bdi-agents/) | beside open and dropped, a goal can be suspended and taken up again |
| [two loops](../design/cognition/loop.md), one in the talk and one between | sleep-time compute, consolidation in sleep, complementary learning systems (the brain) | [Generative Agents](https://arxiv.org/abs/2304.03442), [when to consolidate](https://neurips.cc/virtual/2026/170533) | when it runs matters more than how often |
| [claims](../design/cognition/claims.md) with support and precedence | belief revision, truth maintenance (logic), truth discovery (data) | [a survey of truth discovery](https://arxiv.org/abs/1505.02463) | how far a source can be trusted can itself be estimated from where sources disagree |
| [a correction](../design/cognition/expecting.md) and how far it reaches | the reason of a ruling and distinguishing a case (law), scope inference (agents) | [corrections with a scope](https://www.alphaxiv.org/abs/2612.learning-from-corrections-with-scoped-memory.pdf), [TellOnce](https://arxiv.org/abs/2606.13174), [revision in people and models](https://wyeoh.github.io/assets/pdf/colm-VasileiouRMY26.pdf) | what was said to be general and what is only inferred are kept apart; models carry a revision to far fewer related beliefs than people do; a rule that is remembered is not yet followed |
| [expecting](../design/cognition/expecting.md), and what a miss means | goal-driven autonomy (planning), imperfect detection (ecology), falsifiable hypotheses (agents) | [expectations in goal reasoning](https://doi.org/10.1609/aaai.v33i01.33019823), [EvoBelief](https://arxiv.org/abs/2610.12789) | what raised a guess never proves it; only what comes later does |
| [joining without melting together](../design/cognition/reflection.md) | record linkage, possible link (registries), persona and conclusion (genealogy) | [Merge Without Measure](https://arxiv.org/abs/2612.15556), [the GENTECH model](https://xml.coverpages.org/GENTECH-DataModelV11.pdf) | six memory systems were read: none says how often it joins wrongly |
| [a want meets its chance](../design/cognition/cycle.md) | predictive encoding, opportunistic planning (psychology), just-in-time intervention (health) | [being reminded of pending goals](https://apatalano.faculty.wesleyan.edu/files/2019/07/Patalano_Seifert_1997.pdf), [T-Mem](https://arxiv.org/abs/2606.15405) | what shares no word with the question is found when the later situations were thought of at writing |
| [the story](../design/cognition/story.md), and what else it could be | premature closure, guided reflection (medicine), competing hypotheses (intelligence work) | [a trial with students](https://pmc.ncbi.nlm.nih.gov/articles/PMC6265413/), [thought-tracing](https://arxiv.org/abs/2502.11881) | asking for other readings did not make the students more accurate |
| words stay with who was there | audience-bound memory, security trimming (search) | [access over the whole life of a memory](https://arxiv.org/abs/2609.36373) | access is checked at every request and for everything derived, not only when something is found |
