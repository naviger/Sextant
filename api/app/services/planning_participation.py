"""Resolve the organizations a cycle includes and the reason for each inclusion."""

from collections import defaultdict

from app.schemas import (
    PlanningParticipationGroup,
    PlanningParticipationOrganization,
    PlanningParticipationRoster,
    PlanningParticipationSource,
)


def is_closed(status):
    return str(status or "").strip().lower() in {"completed", "archived"}


def resolve_roster(db, cycle, is_active_organization, *, include_group_members=True):
    organizations = db.collection("organizations")
    participants = db.collection("planning_cycle_participants")
    groups = db.collection("strategic_groups")
    sources = defaultdict(list)
    group_rows = []

    if owner := cycle.get("owner_organization_id"):
        sources[owner].append(PlanningParticipationSource(kind="owner"))

    for participant in participants.find({"planning_cycle_id": cycle["_key"]}):
        participant_id = participant["participant_id"]
        if participant["participant_type"] == "organization":
            sources[participant_id].append(PlanningParticipationSource(kind="direct"))
            continue
        if participant["participant_type"] != "strategic_group" or not include_group_members:
            continue

        group = groups.get(participant_id) if groups.has(participant_id) else {}
        name = group.get("name") or participant_id
        active = str(group.get("status") or "").strip().lower() == "active"
        members = set()
        if active:
            memberships = db.collection("strategic_group_memberships")
            members = {row["organization_id"] for row in memberships.find({"strategic_group_id": participant_id})
                       if is_active_organization(organizations, row["organization_id"])}
        group_rows.append(PlanningParticipationGroup(
            id=participant_id, name=name, active=active, active_member_count=len(members),
        ))
        for organization_id in members:
            sources[organization_id].append(PlanningParticipationSource(
                kind="group", group_id=participant_id, group_name=name,
            ))

    def source_order(source):
        return ({"owner": 0, "direct": 1, "group": 2}[source.kind], source.group_name or "", source.group_id or "")

    rows = [
        PlanningParticipationOrganization(
            organization_id=key,
            name=(organizations.get(key).get("name") if organizations.has(key) else None) or key,
            sources=sorted(reasons, key=source_order),
        )
        for key, reasons in sources.items()
    ]
    return PlanningParticipationRoster(
        organizations=sorted(rows, key=lambda row: (row.name.casefold(), row.organization_id)),
        groups=sorted(group_rows, key=lambda row: (row.name.casefold(), row.id)),
    )
