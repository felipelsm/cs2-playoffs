"""
Built-in tournament presets. Team names must match VRS names exactly
(see the team picker in the app if a name changes).
"""

PRESETS = {
    "PGL Major Singapore 2026 (Nov 25 - Dec 13)": {
        "format": "Valve Major (32 teams)",
        "start": "2026-11-25",
        "major_bo": ("valve", "valve", "valve"),
        "final_bo": 3,
        "stage3": ["MOUZ", "Vitality", "FURIA", "Spirit", "Aurora", "BETBOOM", "Falcons", "Legacy"],
        "stage2": ["FUT", "Nemiga", "The MongolZ", "G2", "1win", "Natus Vincere", "Astralis", "MIBR"],
        "stage1": [
            "PARIVISION", "Liquid", "HEROIC", "Ninjas in Pyjamas", "FaZe", "Eternal Fire",
            "100 Thieves", "9z", "M80", "DENDELE", "Imperial", "Wildcard", "BC.Game",
            "FlyQuest", "Chinggis Warriors", "Lynn Vision",
        ],
    },
}
