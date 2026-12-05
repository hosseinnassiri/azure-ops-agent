"""Policy compliance sync (FR-8): non-compliant resources and the assignments they break.

  (:Resource)-[:NON_COMPLIANT_WITH {definitionAction, timestamp}]->(:PolicyAssignment)

Every run is a full replacement for this source: an edge that is no longer reported means
the resource became compliant, so the caller reconciles after each write.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from opsagent_graph.model import GraphBatch

SOURCE = "policy"

QUERY = """
policyresources
| where type =~ 'microsoft.policyinsights/policystates'
| where properties.complianceState =~ 'NonCompliant'
| project resourceId = tolower(tostring(properties.resourceId)),
    assignmentId = tolower(tostring(properties.policyAssignmentId)),
    assignmentName = tostring(properties.policyAssignmentName),
    definitionAction = tostring(properties.policyDefinitionAction),
    timestamp = tostring(properties.timestamp)
"""

ASSIGNMENTS_QUERY = """
policyresources
| where type =~ 'microsoft.authorization/policyassignments'
| project id = tolower(id), name, displayName = tostring(properties.displayName),
    enforcementMode = tostring(properties.enforcementMode),
    policyDefinitionId = tolower(tostring(properties.policyDefinitionId))
"""


def build_batch(
    states: Iterable[Mapping[str, Any]], assignments: Iterable[Mapping[str, Any]] = ()
) -> GraphBatch:
    b = GraphBatch()
    for a in assignments:
        b.add_node(
            "PolicyAssignment",
            str(a["id"]).lower(),
            name=a.get("name"),
            displayName=a.get("displayName"),
            enforcementMode=a.get("enforcementMode"),
            policyDefinitionId=a.get("policyDefinitionId"),
        )
    for s in states:
        aid = str(s["assignmentId"]).lower()
        rid = str(s["resourceId"]).lower()
        if (("PolicyAssignment", aid)) not in b.nodes:
            b.add_node("PolicyAssignment", aid, name=s.get("assignmentName"))
        b.add_edge(
            "NON_COMPLIANT_WITH",
            ("Resource", rid),
            ("PolicyAssignment", aid),
            effect=s.get("definitionAction"),
            timestamp=s.get("timestamp"),
        )
    return b
