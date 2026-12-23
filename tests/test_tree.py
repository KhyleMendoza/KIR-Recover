from kir_recover.core.model import DeletedFile, Health
from kir_recover.core.tree import FileTree, Folder, is_system


def make():
    files = [
        DeletedFile("a.jpg", "C:\\Users\\Ana\\Trip", 10, deleted=50.0),
        DeletedFile("b.jpg", "C:\\Users\\Ana\\Trip\\Day 2", 20, deleted=60.0),
        DeletedFile("c.jpg", "C:\\Users\\Ana\\Trip\\Day 2", 30, health=Health.LOST),
        DeletedFile("loose.txt", "C:\\Users\\Ana", 5, deleted=70.0),
    ]
    ticked = {}
    gone = {"C:\\Users\\Ana\\Trip"}
    return files, ticked, gone, FileTree(files, gone, ticked)


def test_ticking_a_folder_takes_everything_recoverable_inside():
    files, ticked, gone, tree = make()
    trip = tree.by_path["C:\\Users\\Ana\\Trip"]
    assert (trip.count, trip.savable, trip.size, trip.deleted) == (3, 2, 60, 60.0)
    tree.tick_folder(trip, True)
    assert {f.name for f in ticked.values()} == {"a.jpg", "b.jpg"}
    assert tree.state(trip) == 2 and tree.state(tree.top) == 1
    tree.tick_file(files[0], False)
    assert tree.state(trip) == 1
    again = FileTree(files[1:], gone, ticked)  # A new filter keeps the choice.
    assert again.top.ticked == 1
    again.tick_folder(again.top, False)
    assert not ticked and again.top.ticked == 0


def test_recent_shows_a_deleted_folder_as_one_item():
    _, _, _, tree = make()
    names = {i.name for i in tree.recent()}
    assert names == {"Trip", "loose.txt"}
    assert tree.by_path["C:\\Users\\Ana\\Trip\\Day 2"].gone
    assert not tree.by_path["C:\\Users\\Ana"].gone


def test_search_and_system_files():
    _, _, _, tree = make()
    assert {i.name for i in tree.search("day")} == {"Day 2"}
    assert [i.name for i in tree.search("LOOSE txt")] == ["loose.txt"]
    assert all(isinstance(i, (Folder, DeletedFile)) for i in tree.search("a"))
    assert is_system(DeletedFile("x.dll", "C:\\Windows\\System32", 1))
    assert is_system(DeletedFile("x.jpg", "C:\\Users\\Ana\\AppData\\Local", 1))
    assert not is_system(DeletedFile("x.jpg", "C:\\Users\\Ana\\Pictures", 1))
