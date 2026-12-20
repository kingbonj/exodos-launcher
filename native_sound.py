# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapters for inspected, supplied DOS sound routes and preset differences.

The registry records exceptional native routes, not a list inferred from an
emulator's gus=true flag. Original batches and sound preset files stay intact.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import fnmatch
import re

DIRECT = {"DRace99", "Breaklin", "ThunZone", "CombatAi", "UBodyBlo", "StarFite"}
MENUS = {"soltys", "slige", "eXoWAD"}
HYBRID = {"ironcros", "iuc2", "BattleWr", "BlackKni", *DIRECT, *MENUS}
NOTES = {
    "DRace99": "The supplied Desert Race launcher uses its native Gravis soundtrack.",
    "Breaklin": "Uses the game's native /SOUND GUS option. Other game settings stay in place.",
    "ThunZone": "Thunder Zone detects the native Ultrasound for music and effects.",
    "CombatAi": "Uses the supplied native Ultrasound selection, CAP -a 2.",
    "UBodyBlo": "Choose Gravis on the game's first sound-selection screen. Its original instructions and other choices remain available.",
    "StarFite": "The bootable game's own startup initializes its native Ultrasound MIDI support.",
    "lemm3": "Gravis launches the supplied L3GUS floppy edition. Original settings keeps the floppy/CD version menu.",
    "LSL6CD": "The supplied Gravis route is the floppy edition. The original version choices remain available.",
    "dune2": "The supplied Gravis route is Super Dune II Classic. Original settings keeps all game/mod choices.",
    "OneMustF": "Single-player uses the supplied Gravis profile. The original single-player/network menu remains available.",
    "ironcros": "Uses the supplied native Gravis music driver with Sound Blaster effects. The original notes limit Ultrasound alone to music or effects.",
    "iuc2": "The supplied Gravis preset combines native Gravis music with its Sound Blaster digital-effects driver.",
    "BattleWr": "The supplied Gravis music driver runs alongside the game's existing Sound Blaster 16 digital-effects driver.",
    "BlackKni": "Uses the supplied native GF1 MIDI driver and UltraMID, with the existing Sound Blaster digital-effects driver.",
    "HocusPoc": "Launcher sound choices preserve existing save data. The game's original card-change menu can erase saves.",
    "soltys": "Select Gravis in the supplied native setup/menu. The launcher keeps the game's other choices available.",
    "slige": "Choose a supported Gravis option in the supplied DOOM menu. Other mods keep their original sound choices.",
    "eXoWAD": "Choose a supported Gravis option in the supplied DOOM menus. Gravis is not forced onto other bundled mods.",
}


def note(ident):
    return NOTES.get(ident, "")


def direct_supported(game):
    patterns={"DRace99":r"(?im)^\s*@?(?:call\s+)?!RACE!(?:\.BAT)?\s*$",
        "Breaklin":r"(?im)^\s*@?(?:call\s+)?bl(?:\.exe)?(?:\s+/SOUND\s+GUS)?\s*$",
        "ThunZone":r"(?im)^\s*@?tzone(?:\.exe)?\s*$",
        "CombatAi":r"(?im)^\s*@?CAP\s+-a\s+2\s*$",
        "UBodyBlo":r"(?im)^\s*@?ultimate(?:\.exe)?\s*$",
        "StarFite":r"(?im)^\s*@?boot\s+-l\s+c\s*$"}
    return game.id in patterns and bool(re.search(patterns[game.id],game.config.read_text(encoding="utf-8",errors="replace")))


def label(game, lines, labels, sound):
    choices = ("GUS", "GRAVIS") if sound == "gravis" else ("SB16", "SB")
    for name in choices:
        if name in labels: return name
    if game.id == "Zone66":
        name = "MT32" if sound=="gravis" else "SB16"
        required = r"(?im)^\s*@?zone66\s+/u\s*$" if sound=="gravis" else r"(?im)^\s*@?zone66\s+/s\s*$"
        if name in labels and re.search(required,"\n".join(lines)): return name
    if game.id == "lemm3":
        name = "EPI2" if sound=="gravis" else "EPI1"
        if name in labels and any("l3gus" in line.casefold() for line in lines): return name
    if game.id == "dune2" and sound == "gravis" and "SD2GUS" in labels:
        return "SD2GUS"
    return None


@dataclass
class Branch:
    batch: Path
    lines: list[str]
    label: str | None
    copies: list[tuple[Path, Path]]
    deletes: list[Path]
    options: dict[str, str]
    nested: bool = False


def branch(game, entry_batch, sound):
    import core
    batch = entry_batch
    lines, labels = core._labels(core._read_batch(batch))
    nested = False
    if game.id == "OneMustF" and not label(game,lines,labels,sound):
        candidate = core._case(game.directory/"OMF/run.bat")
        if not candidate.is_file(): return None
        batch = candidate
        lines, labels = core._labels(core._read_batch(batch))
        nested = True
    if sound == "gravis" and game.id in MENUS:
        return Branch(batch,lines,None,[],[],{},nested)
    name = label(game,lines,labels,sound)
    if name is None: return None
    start = labels[name]
    end = min((number for number in labels.values() if number>start),default=len(lines))
    current = batch.parent
    copies = []; patterns = []; options = {}
    for number in range(start+1,end):
        command = lines[number].strip().lstrip("@")
        if game.id == "ironcros" and sound == "gravis" and re.match(r"(?i)^copy\s+\.\\sb16\\",command):
            command = re.sub(r"(?i)\.\\sb16\\",r".\\gus\\",command,count=1)
            lines[number] = command
        cd = re.fullmatch(r"cd\s*(\.\.|\s+.+)",command,re.I)
        if cd:
            current = core._dos_path(current,cd.group(1),game.directory)
            continue
        match = re.fullmatch(r'copy\s+("[^"]+"|\S+)(?:\s+("[^"]+"|\S+))?',command,re.I)
        if match:
            source = core._dos_path(current,match.group(1),game.directory)
            destination = core._dos_path(current,match.group(2) or ".",game.directory)
            files = [p for p in source.parent.iterdir() if p.is_file() and (source.name=="*.*" or fnmatch.fnmatchcase(p.name.casefold(),source.name.casefold()))]
            if not files: raise ValueError("Missing sound profile files: "+str(source))
            for path in files:
                target = core._case(destination/path.name if destination.is_dir() or destination.name=="." else destination)
                if not target.resolve().is_relative_to(game.directory.resolve()): raise ValueError("Sound profile destination leaves game directory")
                copies.append((path,target))
            lines[number] = "rem Sound profile prepared by eXoDOS Launcher"
        delete = re.fullmatch(r"(?:del|erase)\s+(\S+)",command,re.I)
        if delete:
            patterns.append(core._dos_path(current,delete.group(1),game.directory))
            lines[number] = "rem Obsolete sound files handled by eXoDOS Launcher"
        setting = re.fullmatch(r'CONFIG\s+-set\s+"?([\w]+)\s*=\s*([^"\r\n]+)"?',command,re.I)
        if setting:
            key,value = setting.group(1).casefold(),setting.group(2).strip()
            if key in {"gusbase","gusirq","gusdma","gusrate","sbbase","irq","dma","hdma","sbtype","gus"}:
                options[key] = value
    if game.id=="BlackKni" and sound=="gravis":
        # The packaged GUS preset accidentally contains the MPU driver. The
        # game's SETM lists GF1MIDI.ADV as its native Gravis selection, requires
        # UltraMID, and installs it as MIDPAK.ADV (the executable's load name).
        # Select that supplied driver without modifying the packaged preset.
        driver=core._case(batch.parent/"GF1MIDI.ADV")
        if not driver.is_file() or b"Advanced Gravis UltraSound" not in driver.read_bytes():
            raise ValueError("Black Knight's supplied native GF1 MIDI driver is missing")
        copies=[(driver,target) if target.name.casefold()=="midpak.adv" else (source,target) for source,target in copies]
    targets = {target.resolve() for _,target in copies}
    deletes = []
    for pattern in patterns:
        for path in pattern.parent.iterdir():
            if path.is_file() and fnmatch.fnmatchcase(path.name.casefold(),pattern.name.casefold()):
                if path.resolve() not in targets and path.suffix.casefold() not in {".sel",".cfg",".ini",".com",".adv"} and path.name.casefold()!="midi":
                    raise ValueError("Unexpected file deletion in supplied sound selector: "+path.name)
                deletes.append(path)
    return Branch(batch,lines,name,copies,deletes,options,nested)


def direct_config(game, config):
    """Only documented native game switches; no audio-device guessing."""
    if game.id == "Breaklin":
        config,count = re.subn(r"(?im)^(\s*@?(?:call\s+)?bl(?:\.exe)?)(\s*)$",r"\1 /SOUND GUS\2",config)
        if count != 1: raise ValueError("Breakline's supplied BL launch command was not found")
    return config


def alternatives(source):
    """Other supplied card presets for this same destination file."""
    import core
    source = Path(source)
    result = []
    if source.parent.name.casefold() in {"gus","gravis","sb16","sb"}:
        for directory in ("GUS","GRAVIS","SB16","SB"):
            candidate = core._case(source.parent.parent/directory/source.name)
            if candidate.is_file() and candidate.resolve()!=source.resolve(): result.append(candidate)
    elif source.suffix.casefold() in {".gus",".sb"}:
        for suffix in (".GUS",".SB"):
            candidate = core._case(source.with_suffix(suffix))
            if candidate.is_file() and candidate.resolve()!=source.resolve(): result.append(candidate)
    return list(dict.fromkeys(result))


def _entries(data):
    text=data.decode("cp437")
    if any(ord(c)<9 or 13<ord(c)<32 for c in text): return None
    section=""; result={}
    for line in text.splitlines():
        heading=re.fullmatch(r"\s*\[([^]]+)\]\s*",line)
        if heading: section=heading.group(1).casefold(); continue
        if line.lstrip().startswith((";","#","//")): continue
        field=re.match(r"\s*([\w.]+)(\s*=\s*|[ \t]+)(.+?)\s*$",line)
        if field: result[(section,field.group(1).casefold())]=field.group(3)
    return result if result else None


def merge(current, selected, variants, filename):
    """Apply only supplied card differences, preserving other current bytes.

    Equal-length binary presets expose exact card bytes; a current longer file
    keeps its user-data tail. Text presets are merged by changed field name.
    Driver executables/scripts are variant files and are replaced as supplied.
    """
    if not variants: return selected
    if all(other==selected for other in variants): return current
    # Batch files and native driver programs are complete card variants, not
    # keyed configuration files. Their commands can superficially look like
    # whitespace-separated settings and must never be merged as those.
    if Path(filename).suffix.casefold() in {".exe",".com",".drv",".dll",".adv",".ad",".bat",".mus",".add"}:
        return selected
    if Path(filename).name.casefold() in {"orion.ini","guilty.ini"}:
        # Orion uses a DOS command line, not INI sections. $ and @ options
        # configure its two audio drivers; /d, /l, /j and other game switches
        # belong to the current installation and must stay in place.
        audio=r"(?<!\S)/[$@][A-Za-z][^\s]*"
        switches=re.findall(audio,selected.decode("cp437"))
        if not switches: raise ValueError("Orion's supplied profile has no native audio switches")
        replacement=" ".join(switches); first=True
        def sound_switch(match):
            nonlocal first
            if first:
                first=False
                return replacement
            return ""
        text=re.sub(audio,sound_switch,current.decode("cp437"))
        if first: text=text.rstrip("\r\n")+" "+replacement+"\r\n"
        return text.encode("cp437")
    current_fields=_entries(current); selected_fields=_entries(selected)
    other_fields=[_entries(other) for other in variants]
    if current_fields is not None and selected_fields is not None and all(fields is not None for fields in other_fields):
        changed={key:value for key,value in selected_fields.items() if any(fields.get(key)!=value for fields in other_fields)}
        changed={key:value for key,value in changed.items() if not (key[0] in {"keydefinitions","controls","screen setup"}
            or key[1].startswith(("key_","mouse","joystick","screen","playername")))}
        section=""; output=[]; seen=set()
        for line in current.decode("cp437").splitlines(keepends=True):
            heading=re.fullmatch(r"\s*\[([^]]+)\]\s*",line.strip())
            if heading: section=heading.group(1).casefold()
            field=re.match(r"(\s*)([\w.]+)(\s*=\s*|[ \t]+)(.*?)(\r*\n|\Z)",line)
            key=(section,field.group(2).casefold()) if field else None
            if key in changed:
                line=field.group(1)+field.group(2)+field.group(3)+changed[key]+field.group(5)
                seen.add(key)
            output.append(line)
        # Missing sound fields may be appended in their original section only
        # by using a dedicated sound file; do not misplace keys into controls.
        if set(changed)-seen:
            if any(section for section,_ in set(changed)-seen):
                raise ValueError("Existing sound configuration is missing a required section/field")
            ending="\r\n" if b"\r\n" in current else "\n"
            output.append(ending+ending.join(key[1]+" "+changed[key] for key in changed if key not in seen)+ending)
        return "".join(output).encode("cp437")
    # Pure audio-only blobs have variable-length native formats; no game saves
    # or key bindings are stored in these explicitly named sound files.
    if Path(filename).name.casefold() in {"audio.cfg","sound.cfg","midas.cfg","soundcrd.inf"}:
        return selected
    common=min([len(selected),*(len(other) for other in variants)])
    offsets=[number for number in range(common) if any(other[number]!=selected[number] for other in variants)]
    if not offsets: return current
    if len(current)<common: raise ValueError("Existing game configuration is shorter than its supplied sound presets")
    output=bytearray(current)
    if len(output)<len(selected): output.extend(selected[len(output):])
    for number in offsets: output[number]=selected[number]
    return bytes(output)
