# SPDX-License-Identifier: GPL-3.0-or-later
"""Ranked collection behavior without starting GTK or touching user state."""
import ast
from functools import cmp_to_key
from pathlib import Path
from types import SimpleNamespace
import unittest

import app


def launcher_methods():
    """Exercise the real handlers with small widget interfaces, without GTK."""
    tree = ast.parse(Path(app.__file__).read_text(encoding='utf-8'))
    launcher = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name=='Launcher')
    names = {'row_filter','row_sort','filters_changed','filter_games','top100_game','open_top100_entry'}
    functions = [node for node in launcher.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'top100_ranks':app.top100_ranks, 'search_terms':lambda text:text.casefold().split()}
    exec(compile(ast.Module(body=functions,type_ignores=[]),app.__file__,'exec'),namespace)
    return namespace


METHODS = launcher_methods()


class Option:
    def __init__(self, value):self.value=value
    def get_active_id(self):return self.value
    def set_active_id(self,value):self.value=value


def row(ident, name, search='', sounds=('original','gravis')):
    return SimpleNamespace(game=SimpleNamespace(id=ident,name=name,sounds=sounds), search_text=search or name.casefold())


class Top100Tests(unittest.TestCase):
    def setUp(self):
        self.rows = [row('heroes','Heroes II','heroes ii price of loyalty'),
                     row('gta','Grand Theft Auto','grand theft auto london'),
                     row('other','Another game')]
        self.context = SimpleNamespace(
            hardware=Option('any'),search=SimpleNamespace(get_text=lambda:''),library_filter=Option('top100'),
            sort_combo=Option('name'),catalogue={'heroes':{'top100_rank':22,'top100_ranks':[22,75]},
                                              'gta':{'top100_rank':8,'top100_ranks':[8,90]},'other':{}},
            manager=SimpleNamespace(running={}),is_favorite=lambda ident:ident=='other',
            game_summary=lambda ident:{'last_played':None,'playtime_seconds':0})
        self.context.row_filter=lambda item:METHODS['row_filter'](self.context,item)
        self.context.games=[item.game for item in self.rows]
        self.context.rows={item.game.id:item for item in self.rows}
        self.context.top100_game=lambda entry:METHODS['top100_game'](self.context,entry)

    def shown(self):
        selected = [item for item in self.rows if METHODS['row_filter'](self.context,item)]
        return sorted(selected,key=cmp_to_key(lambda a,b:METHODS['row_sort'](self.context,a,b)))

    def test_only_integer_ranks_one_to_one_hundred_are_accepted(self):
        for value in [None, [], '1', True, False, 1.0, float('nan'), 0, -1, 101, 10**100]:
            self.assertEqual(app.top100_ranks({'top100_rank':value}),())
        self.assertEqual(app.top100_ranks(None),())
        self.assertEqual(app.top100_ranks({'top100_rank':100}),(100,))
        self.assertEqual(app.top100_ranks({'top100_rank':8,'top100_ranks':[90,8,1,True,None,{},[],101]}),(1,8,90))

    def test_multiple_source_entries_stay_one_game_ordered_by_earliest_rank(self):
        self.assertEqual([item.game.id for item in self.shown()],['gta','heroes'])
        self.context.catalogue['heroes']['top100_ranks']=[3,22,75]
        self.assertEqual([item.game.id for item in self.shown()],['heroes','gta'])

    def test_equal_ranks_have_a_stable_title_then_id_order(self):
        self.context.catalogue['heroes']['top100_rank']=8
        self.context.catalogue['heroes']['top100_ranks']=[8]
        self.assertEqual([item.game.id for item in self.shown()],['gta','heroes'])

    def test_search_and_sound_filters_intersect_the_collection(self):
        self.context.search.get_text=lambda:'london'
        self.assertEqual([item.game.id for item in self.shown()],['gta'])
        self.context.hardware.value='creative'
        self.assertEqual(self.shown(),[])
        self.context.hardware.value='gravis'
        self.assertEqual([item.game.id for item in self.shown()],['gta'])
        self.context.search.get_text=lambda:'price of loyalty'
        self.assertEqual([item.game.id for item in self.shown()],['heroes'])

    def test_all_source_titles_are_available_as_search_aliases(self):
        metadata={'top100_titles':['Heroes II',' Price of Loyalty ',None,[],42,'London']}
        self.assertEqual(app.top100_titles(metadata),['Heroes II','Price of Loyalty','London'])
        self.assertEqual(app.top100_titles({'top100_titles':'London'}),[])

    def test_tooltip_preserves_rank_to_title_alignment_and_all_package_ranks(self):
        note=app.top100_note({'top100_rank':22,'top100_ranks':[False,75,22],
                              'top100_titles':['Invalid','Price of Loyalty','Heroes II']})
        self.assertIn('#22 · Heroes II',note)
        self.assertIn('#75 · Price of Loyalty',note)
        self.assertNotIn('Invalid',note)
        self.assertEqual(app.top100_note({'top100_rank':True}),'')

    def test_other_collections_keep_their_sort_and_favourites_behavior(self):
        self.context.library_filter.value='all'
        self.assertEqual([item.game.id for item in self.shown()],['other','gta','heroes'])
        self.context.library_filter.value='favorites'
        self.assertEqual([item.game.id for item in self.shown()],['other'])

    def test_switching_collection_does_not_replace_the_saved_sort_or_hardware(self):
        context=self.context
        context.sort_combo.value='year'
        context.saved_ui={'filter':'all','sort':'year','hardware':'any'}
        context.loading_controls=False
        calls=[]
        context.state_call=lambda *args:calls.append(args)
        context.filter_games=lambda:None
        context.update_selected_status=lambda:None
        METHODS['filters_changed'](context)
        self.assertEqual(calls,[('set_ui','filter','top100')])
        self.assertEqual(context.sort_combo.value,'year')
        self.assertEqual(context.hardware.value,'any')

    def test_refiltering_keeps_a_visible_selected_game(self):
        context=self.context
        selected=self.rows[0]
        selections=[]
        context.listbox=SimpleNamespace(invalidate_filter=lambda:None,invalidate_sort=lambda:None,
            get_selected_row=lambda:selected,get_children=lambda:self.rows,
            select_row=lambda item:selections.append(item))
        context.update_counts=lambda:None
        context.show_empty=lambda:self.fail('Visible selection should not become empty')
        METHODS['filter_games'](context)
        self.assertEqual(selections,[])

    def test_empty_ranked_collection_clears_hidden_selection(self):
        context=self.context
        context.catalogue={}
        selections=[]
        empty=[]
        context.listbox=SimpleNamespace(invalidate_filter=lambda:None,invalidate_sort=lambda:None,
            get_selected_row=lambda:self.rows[0],get_children=lambda:self.rows,
            select_row=lambda item:selections.append(item))
        context.update_counts=lambda:None
        context.show_empty=lambda:empty.append(True)
        METHODS['filter_games'](context)
        self.assertEqual(selections,[None])
        self.assertEqual(empty,[True])

    @staticmethod
    def ranking():
        return [{'rank':rank,'title':f'Title {rank}','year':1995,
                 'url':f'https://playclassic.games/games/dos/play/title-{rank}/','id':None}
                for rank in range(1,101)]

    def test_complete_source_ranking_keeps_shared_and_missing_entries_distinct(self):
        ranking=self.ranking()
        ranking[0].update(id='heroes',note='Base game')
        ranking[1].update(id='heroes',note='Expansion in the same package')
        ranking[2].update(id=None,note='Windows title')
        result=app.top100_entries(list(reversed(ranking)))
        self.assertEqual([entry['rank'] for entry in result],list(range(1,101)))
        self.assertEqual([entry['id'] for entry in result[:3]],['heroes','heroes',None])
        self.assertEqual(result[2]['note'],'Windows title')

    def test_incomplete_duplicate_or_malformed_source_ranking_is_rejected(self):
        for invalid in [None,{},self.ranking()[:-1],self.ranking()+[self.ranking()[0]]]:
            with self.assertRaises(ValueError):app.top100_entries(invalid)
        ranking=self.ranking()
        ranking[0]['rank']=True
        with self.assertRaises(ValueError):app.top100_entries(ranking)
        ranking=self.ranking()
        ranking[0]['title']=' '
        with self.assertRaises(ValueError):app.top100_entries(ranking)

    def test_only_explicit_https_playclassic_game_links_are_enabled(self):
        valid='https://playclassic.games/games/dos/play/doom/'
        self.assertEqual(app.top100_url(valid),valid)
        for invalid in [None,1,'http://playclassic.games/games/doom/',
                        'https://playclassic.games.evil/games/doom/',
                        'https://user@playclassic.games/games/doom/',
                        'https://playclassic.games:443/games/doom/',
                        'https://playclassic.games/top-100-dos-games/',
                        '//playclassic.games/games/doom/','javascript:alert(1)',
                        valid+'\n',valid+'\\other']:
            self.assertIsNone(app.top100_url(invalid))

    def test_bad_source_url_is_disabled_without_losing_the_rank(self):
        ranking=self.ranking()
        ranking[0].update(id=True,year=[],url='https://elsewhere.example/game')
        result=app.top100_entries(ranking)
        self.assertEqual(len(result),100)
        self.assertIsNone(result[0]['id'])
        self.assertIsNone(result[0]['url'])
        self.assertEqual(result[0]['year'],'')

    def test_source_entry_availability_uses_live_game_and_row_identity(self):
        self.assertIs(METHODS['top100_game'](self.context,{'id':'heroes'}),self.rows[0].game)
        self.context.games=[game for game in self.context.games if game.id!='heroes']
        self.assertIsNone(METHODS['top100_game'](self.context,{'id':'heroes'}))
        self.assertIsNone(METHODS['top100_game'](self.context,{'id':None}))

    def test_opening_a_rank_targets_details_only_and_keeps_the_local_collection(self):
        context=self.context
        events=[]
        context.search=SimpleNamespace(set_text=lambda text:events.append(('search',text)))
        context.hardware.value='creative'
        context.filter_games=lambda:events.append(('filter',))
        context.present_library=lambda:events.append(('present',))
        context.open_details=lambda ident:events.append(('details',ident))
        context.launch_selected=lambda:self.fail('A ranked title must not launch the game')
        context.top100_dialog=SimpleNamespace(destroy=lambda:events.append(('close-dialog',)))
        self.assertTrue(METHODS['open_top100_entry'](context,{'id':'heroes'}))
        self.assertEqual(events[-1],('details','heroes'))
        self.assertEqual(context.library_filter.value,'top100')
        self.assertEqual(context.hardware.value,'any')

    def test_missing_or_removed_rank_never_opens_a_different_game(self):
        context=self.context
        events=[]
        context.top100_dialog=SimpleNamespace(update_availability=lambda:events.append('refreshed'))
        context.open_details=lambda *_:self.fail('Missing entry fell back to a different title')
        self.assertFalse(METHODS['open_top100_entry'](context,{'id':'removed'}))
        self.assertEqual(events,['refreshed'])


if __name__=='__main__':unittest.main()
