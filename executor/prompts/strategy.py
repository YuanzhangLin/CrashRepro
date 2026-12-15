from pathlib import Path


def _load_mutation_strategies() -> str:
    strategy_path = Path(__file__).with_name("mutation_strategies.md")
    try:
        return strategy_path.read_text(encoding="utf-8")
    except OSError:
        return """
# Mutation Strategy Specification

Generate only crash-relevant, GUI-reachable mutation tasks. Each mutation must
inherit explicit crash anchors from the original analysis, explain what
condition it changes or validates, and distinguish execution blockers from
root-cause conditions.
"""


MUTATION_STRATEGIES = _load_mutation_strategies()
