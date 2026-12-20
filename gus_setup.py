# SPDX-License-Identifier: GPL-3.0-or-later
"""Native GUS startup for twelve locally inspected supplemental DOS games.

Only reads installed audio configuration. Supplied setup programs own changes
to their sound settings; this module never writes profiles, markers or saves.
"""
import configparser
from pathlib import Path, PurePosixPath
import re

SUPPORTED = frozenset({'AlienAly','SerfCity','7thguest','ClFoThMa','gnb5dd','Dstroy',
                       'gnb3fp','LODP196','MadSpace','NORMAL','PanzerGe','SSF2T'})

_NOTES = {
 'AlienAly':'Uses the supplied native SETGUS drivers and UltraMID. Game saves stay in place.',
 'ClFoThMa':'Uses the supplied native CLUBSOCC U launch and UltraMID.',
 '7thguest':'Uses the verified GF1MIDI native Gravis music preset with Sound Blaster speech. Existing native settings are retained.',
 'gnb3fp':'First select Gravis in the native SOUND installer. Its saved driver selection is retained. The game and editor menu stays available.',
 'gnb5dd':'This native Gravis route launches Volume III only. Other volumes remain available through Original game settings.',
 'PanzerGe':'First select Gravis in the supplied native SOUND installer. Later launches retain the saved choice.',
 'NORMAL':'Choose US or UK as usual. Select Gravis for music and effects once in that version\'s installer. Saved settings bypass setup later.',
 'SSF2T':'Choose Gravis UltraSound for digital audio and MIDI once in the supplied sound setup. Later launches retain it.',
 'MadSpace':'Select Gravis in SETSOUND once. Its saved SOUND.CFG is retained, together with the single-player/network menu.',
 'Dstroy':'Select Gravis in the game\'s built-in sound selection/options. No undocumented command-line switch or driver-list rewrite is applied.',
 'LODP196':'First choose Sound setup, then Music settings > Gravis Ultrasound > Accept. Later choose Play. Keep at least 580 KB free conventional memory.',
 'SerfCity':'Uses the verified native A32GUS music/effects preset with UltraMID and LOADPATS. Saved native settings bypass the supplied sound installer.'}


def note(ident):
    return _NOTES.get(ident, '')


def _path(game, relative):
    root = Path(game.directory)
    logical = PurePosixPath(relative)
    if logical.is_absolute() or '..' in logical.parts:
        raise ValueError('Invalid native GUS asset path')
    current = root
    for component in logical.parts:
        candidate = current/component
        if not candidate.exists() and current.is_dir():
            matches = [item for item in current.iterdir() if item.name.casefold()==component.casefold()]
            if len(matches)==1:
                candidate = matches[0]
        current = candidate
    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError('Native GUS asset leaves the installed game')
    return current


def _read(game, relative):
    path = _path(game, relative)
    try:
        if path.stat().st_size > 1024*1024:
            return b''
        return path.read_bytes()
    except OSError:
        return b''


def _require(game, *relative):
    for name in relative:
        if not _path(game, name).is_file():
            raise ValueError('Missing supplied native GUS program: '+name)


def _native_driver(game, relative):
    data = _read(game, relative).lower()
    return any(value in data for value in
               (b'gf1midi', b'gf1digi', b'gusmid32', b'gusdig32', b'a32gus'))


def _values(game, relative):
    text = _read(game, relative).decode('cp437', errors='replace')
    return {match.group(1).casefold(): match.group(2).strip()
            for match in re.finditer(r'(?im)^\s*([a-z]\w*)\s*=\s*([^\r\n;]*)',text)}


def _hmi(game, relative, normality=False):
    values = _values(game, relative)
    if normality:
        return values.get('soundcard','').lower() in {'0xe023','0xe027'} and values.get('musiccard','').lower()=='0xa00a'
    text = _read(game, relative).decode('cp437', errors='replace')
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
        sections = {section.casefold():section for section in parser.sections()}
        return (parser.get(sections.get('digital',''),'DeviceID',fallback='').strip().lower() in {'0xe023','0xe027'}
                and parser.get(sections.get('midi',''),'DeviceID',fallback='').strip().lower()=='0xa00a')
    except configparser.Error:
        return False


def _groovie(game, relative='T7G/GROOVIE.INI'):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(_read(game,relative).decode('cp437',errors='replace'))
        sections = {section.casefold():section for section in parser.sections()}
        selected = parser.get(sections.get('main',''),'midi',fallback='').strip()
        driver = parser.get(sections.get(selected.casefold(),''),'xmi',fallback='').strip().strip('"').replace('\\','/')
        return PurePosixPath(driver).name.casefold()=='gf1midi.adv'
    except configparser.Error:
        return False


def _setup_message():
    return ['echo Select native Gravis UltraSound and save the sound settings.',
            'echo Native GUS I/O: %ULTRASND% (port,DMA,DMA,IRQ,IRQ).',
            'echo Do not select SBOS or MegaEM emulation.']


def _card_environment(config):
    section = re.search(r'(?ims)^\s*\[gus\]\s*$(.*?)(?=^\s*\[|\Z)',config)
    values = dict((key.casefold(),value.strip()) for key,value in
                  re.findall(r'(?im)^\s*(gusbase|gusirq|gusdma)\s*=\s*([^\r\n;#]+)',section.group(1) if section else ''))
    try:
        base = int(values.get('gusbase','240'),16)
        irq = int(values.get('gusirq','5'))
        dma = int(values.get('gusdma','3'))
    except ValueError as error:
        raise ValueError('Invalid native GUS I/O settings') from error
    if not (0x200<=base<=0x3f0 and 0<=irq<=15 and 0<=dma<=7):
        raise ValueError('Invalid native GUS I/O settings')
    return f'{base:x},{dma},{dma},{irq},{irq}'


def _ssi(game, folder, program, sound='SOUND.BAT'):
    prefix = folder+'/' if folder else ''
    _require(game,prefix+sound,prefix+'LOADPATS.EXE')
    lines = ['cd \\'+folder.replace('/','\\')]
    if _native_driver(game,prefix+'SOUND.CFG'):
        lines.append('LOADPATS')
    else:
        lines += _setup_message()+['call '+sound]
    return lines+[program]


def build(game, config):
    """Return a native startup config; preserve mounts and all other sections."""
    if game.id not in SUPPORTED:
        raise ValueError('No supplemental native GUS route for '+str(game.id))
    parts = re.split(r'(?im)^\s*\[autoexec\]\s*$',config,maxsplit=1)
    if len(parts)!=2:
        raise ValueError('The game configuration has no DOS startup section')
    mounts = [line for line in parts[1].splitlines()
              if re.match(r'\s*@?(?:mount|imgmount)\s',line,re.I)]
    if not any(re.match(r'\s*@?(?:mount|imgmount)\s+c\s',line,re.I) for line in mounts):
        raise ValueError('The native GUS route requires the game root mounted as C:')
    # The backend supplies the card's real emulated I/O settings. The twelve
    # reviewed routes use these native DOSBox defaults, not GUS SB emulation.
    lines = mounts+['@echo off','C:','cd \\',
                   'set ULTRADIR=C:\\ULTRASND',
                   'set ULTRASND='+_card_environment(config),
                   'set PATH=C:\\ULTRASND;C:\\ULTRASND\\ULTRAMID;%PATH%']
    ident = game.id
    if ident=='AlienAly':
        _require(game,'SETGUS.BAT','ALNALLEY.EXE','GF166.COM','GF1MIDI.ADV')
        lines += ['ULTRAMID','call SETGUS.BAT','ALNALLEY']
    elif ident=='ClFoThMa':
        _require(game,'CSOCCER/CLUBSOCC.EXE')
        lines += ['ULTRAMID','cd \\CSOCCER','CLUBSOCC U']
    elif ident=='7thguest':
        _require(game,'T7G/T7G.BAT','T7G/GF1MIDI.ADV','ULTRASND/ULTRAMID.EXE')
        lines += ['cd \\T7G','C:\\ULTRASND\\ULTRAMID']
        if not _groovie(game):
            if not _groovie(game,'T7G/GUS/GROOVIE.INI'):
                raise ValueError('The verified native GF1MIDI GROOVIE.INI preset is missing.')
            lines += ['copy /Y GUS\\GROOVIE.INI GROOVIE.INI >NUL']
        lines += ['call T7G']
    elif ident=='gnb3fp':
        _require(game,'run.bat')
        lines += _ssi(game,'','call RUN')
    elif ident=='gnb5dd':
        image = 'Y:\\GNB3.CUE' if any(re.match(r'\s*@?mount\s+y\s',line,re.I) for line in mounts) else 'C:\\cd\\GNB - Final Fury CD 3 (US).cue'
        lines += ['imgmount d "'+image+'" -t cdrom']
        lines += _ssi(game,'GNB3','call START2')
    elif ident=='PanzerGe':
        _require(game,'PG/SOUND.BAT','PG/EXE/PANZER.EXE','PG/EXE/LOADPATS.EXE')
        if not _native_driver(game,'PG/EXE/SOUND.CFG'):
            lines += ['cd \\PG']+_setup_message()+['call SOUND.BAT']
        lines += ['cd \\PG\\EXE','LOADPATS','PANZER']
    elif ident=='NORMAL':
        lines += ['echo 1 - Normality US voice cast','echo 2 - Normality UK voice cast',
                  'choice /C:12 /N','if errorlevel 2 goto GUS_UK']
        has_y = any(re.match(r'\s*@?mount\s+y\s',line,re.I) for line in mounts)
        for label,folder,image in [('GUS_US','INTRPLAY/NORMAL','Y:\\NORMUS.CUE' if has_y else 'C:\\cd\\Normality (USA).cue'),
                                   ('GUS_UK','NORMAL','Y:\\NORMUK.ISO' if has_y else 'C:\\cd\\Normality.iso')]:
            _require(game,folder+'/INSTALL.EXE',folder+'/NORMAL.BAT',folder+'/LOADPATS.EXE')
            lines += [':'+label,'imgmount d "'+image+'" -t cdrom','cd \\'+folder.replace('/','\\')]
            if not _hmi(game,folder+'/CONFIG.INI',normality=True):
                lines += _setup_message()+['echo Choose Sound Setup. Keep the installed game and its destination directory.','INSTALL']
            lines += ['LOADPATS -Q -IINSTGRAV.INI','call NORMAL','goto GUS_END']
        lines += [':GUS_END']
    elif ident=='SSF2T':
        folder='GAMETEK/SSF2T'
        _require(game,folder+'/SETUP.BAT',folder+'/SSF2T.BAT',folder+'/LOADPATS.EXE')
        lines += ['cd \\GAMETEK\\SSF2T']
        if not _hmi(game,folder+'/HMISET.CFG'):
            lines += _setup_message()+['call SETUP.BAT']
        lines += ['LOADPATS','call SSF2T MIDI']
    elif ident=='MadSpace':
        _require(game,'MADSPACE/SETSOUND.EXE','run.bat')
        values = _values(game,'MADSPACE/SOUND.CFG')
        configured = any(re.search(r'gus|gravis|ultra',values.get(key,''),re.I) for key in ['music','fx'])
        lines += ['cd \\MADSPACE']
        if not configured:
            lines += _setup_message()+['SETSOUND']
        lines += ['cd \\','call RUN']
    elif ident=='Dstroy':
        _require(game,'DS.EXE','DATA/GUS.DLL')
        lines += ['echo Select Gravis UltraSound in the game sound selection/options.','DS']
    elif ident=='LODP196':
        _require(game,'LOD.EXE','SETUP.EXE','PLAYMIDI.EXE')
        lines += ['echo 1 - Play with saved music settings',
                  'echo 2 - First-time native Gravis music setup',
                  'echo In setup choose Music settings, Gravis Ultrasound, Accept.',
                  'choice /C:12 /N','if errorlevel 2 SETUP','LOD']
    elif ident=='SerfCity':
        _require(game,'SETTLERS/INSTALL.EXE','SETTLERS/SETTLERS.BAT','SETTLERS/LOADPATS.EXE')
        lines += ['cd \\SETTLERS','ULTRAMID -m100']
        if not _native_driver(game,'SETTLERS/SNDSTUP.DAT'):
            lines += _setup_message()+['echo Change sound settings only. Keep the installed game.','INSTALL']
        lines += ['LOADPATS','call SETTLERS']
    return parts[0].rstrip()+'\n\n[autoexec]\n'+'\n'.join(lines)+'\nexit\n'
