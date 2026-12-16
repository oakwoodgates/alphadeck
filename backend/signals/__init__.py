"""Built-in signal detectors.

Importing the package loads the current per-security detectors in their historical pipeline order; each
module registers its own descriptor. Registration is explicit and deterministic without turning this
greenfield seam into a dynamic plugin framework.
"""

from signals.registry import registered_detectors

# Registration order is observable in CallCard trigger/risk lists and must stay stable: a detector
# appends LAST so it only adds a trigger/risk row and never reorders an existing card.
# isort: off
from signals import insider_conviction as insider_conviction
from signals import catalyst_conviction as catalyst_conviction
from signals import volume_breakout as volume_breakout
from signals import dilution_clock as dilution_clock
from signals import revenue_acceleration as revenue_acceleration
from signals import breakout_52w as breakout_52w
from signals import breakdown as breakdown
from signals import insider_sell as insider_sell
from signals import corporate_catalyst as corporate_catalyst
from signals import corporate_risk as corporate_risk
from signals import share_creep as share_creep
from signals import activist_stake as activist_stake

# isort: on

__all__ = [
    "activist_stake",
    "breakdown",
    "breakout_52w",
    "catalyst_conviction",
    "corporate_catalyst",
    "corporate_risk",
    "dilution_clock",
    "insider_conviction",
    "insider_sell",
    "registered_detectors",
    "revenue_acceleration",
    "share_creep",
    "volume_breakout",
]
