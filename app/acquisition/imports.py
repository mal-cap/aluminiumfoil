"""The `imported` hint: queue identification for files a downloader just dropped.

Only paths inside a configured library path are acted on, after normalising away `..`
and checking that symlinks do not lead back out. Everything else is reported, not
touched. The work queued is exactly what the file watcher would queue for the same file.
"""
import os

from utils import is_library_file

# Most paths one hint may carry.
MAX_PATHS = 1000


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def _inside(path, root):
    """Is `path` strictly below `root`? Both normalised."""
    try:
        return path != root and os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


def resolve_library_file(path, library_paths):
    """(library path, file path) for a file inside a library, or (None, reason)."""
    if not isinstance(path, str) or not path:
        return None, 'not a path'
    if '\x00' in path or not os.path.isabs(path):
        return None, 'not an absolute path'
    filepath = os.path.normpath(path)
    for library_path in library_paths:
        root = os.path.normpath(os.path.abspath(library_path))
        if not _inside(_norm(filepath), _norm(root)):
            continue
        if not is_library_file(filepath):
            return None, 'not a library file'
        real_root = os.path.realpath(root)
        real_file = os.path.realpath(filepath)
        if not _inside(_norm(real_file), _norm(real_root)):
            return None, 'resolves outside the library'
        if not os.path.isfile(real_file):
            return None, 'no such file'
        return library_path, filepath
    return None, 'outside the library paths'


def queue_imported(paths, library_paths, enqueue):
    """Queue each library file in `paths`; return (queued, ignored).

    `enqueue(task_name, input)` is the task queue's enqueue_task.
    """
    queued, ignored = [], []
    for path in paths:
        library_path, result = resolve_library_file(path, library_paths)
        if library_path is None:
            ignored.append({'path': path, 'reason': result})
            continue
        enqueue('handle_file_added', {'library_path': library_path, 'filepath': result})
        queued.append(result)
    return queued, ignored
