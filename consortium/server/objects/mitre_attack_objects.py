import json
import pathlib
from dataclasses import dataclass

with open(
    pathlib.Path(__file__).parent.parent.parent.parent
    / "data"
    / "server"
    / "mitre_attack_data.json"
) as file:
    mitre_attack_data = json.load(file)


# # Dynamically create StrEnum
# MitreAttackTechniqueID = StrEnum(
#     "MitreAttackTechniqueID",
#     {tid.replace(".", "_"): tid for tid in mitre_attack_data.keys()},
# )


@dataclass(frozen=True, slots=True)
class MitreAttackTechnique:
    """A MITRE ATT&CK technique resolved from the bundled technique data."""

    mitre_attack_technique_id: str  # MitreAttackTechniqueID
    name: str
    description: str
    tactics: tuple[str, ...]
    url: str
    platforms: tuple[str, ...]


def resolve_mitre_attack_technique_id(
    mitre_attack_technique_id: str,
) -> MitreAttackTechnique:
    data = mitre_attack_data[mitre_attack_technique_id]  # TODO: Consider a custom error

    return MitreAttackTechnique(
        mitre_attack_technique_id=mitre_attack_technique_id.replace(".", "_"),
        name=data["name"],
        description=data["description"],
        tactics=tuple(data["tactics"]),
        url=data["url"],
        platforms=tuple(data["platforms"]),
    )
