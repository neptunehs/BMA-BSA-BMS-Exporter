"""``.bsa`` lookup by basename (port of ``Core/BsaIndex.cs``).

The engine resolves clips through a VFS name hash, not by filesystem proximity --
and the same basename-first lookup is why a name collision is dangerous.
Measured on the real install, "next to the .atom file" resolves only 3 of 33
sampled references: ``non_cp_atoms`` holds 253 ``.atom`` and 0 ``.bsa``, while
``atoms/demon`` holds 10 and 673 respectively.

So this indexes **basename -> full path** across a configured root, lazily and
once, because a session tree is thousands of files.

A miss is not an error: returning False is what keeps D002 inert rather than
guessing a frame count.

Names are compared case-insensitively (the C# build used
``StringComparer.OrdinalIgnoreCase``), which is also how the engine's own
basename fallback behaves.
"""

import os


class BsaIndex:
    def __init__(self):
        self._by_name = {}          # lowercased basename -> full path
        self._ambiguous = set()     # lowercased basenames seen in >1 directory
        self._roots = []
        self._built = False

    @property
    def roots(self):
        return self._roots

    @property
    def is_built(self):
        return self._built

    @property
    def count(self):
        return len(self._by_name)

    def add_root(self, root):
        """Adds a root. Does not invalidate the existing index."""
        if not root:
            return
        try:
            full = os.path.abspath(root)
        except (ValueError, OSError):
            return
        if full not in self._roots:
            self._roots.append(full)
        self._built = False                 # a new root invalidates what we know

    def clear(self):
        self._roots = []
        self._by_name = {}
        self._ambiguous = set()
        self._built = False

    def try_resolve(self, reference, atom_directory):
        """Resolve a clip reference -> ``(True, path)`` or ``(False, "")``.

        ``atom_directory`` is tried first because it is free and is the right
        answer for author-side layouts. The index is only consulted after that.
        """
        if not reference:
            return False, ""

        name = reference.replace("\\", "/")
        slash = name.rfind("/")
        bare = name[slash + 1:] if slash >= 0 else name
        if len(bare) == 0:
            return False, ""

        if atom_directory:
            try:
                local = os.path.join(atom_directory, bare.replace("/", os.sep))
                if os.path.isfile(local):
                    return True, local
            except (ValueError, OSError):
                pass                        # an invalid path is just a miss

        self._ensure_built()
        path = self._by_name.get(bare.lower())
        return (True, path) if path is not None else (False, "")

    def is_ambiguous(self, bare_name):
        """True when the basename exists in more than one directory."""
        self._ensure_built()
        return bare_name.lower() in self._ambiguous

    def _ensure_built(self):
        if self._built:
            return
        self._built = True
        self._by_name = {}
        self._ambiguous = set()

        for root in self._roots:
            if not os.path.isdir(root):
                continue

            files = []
            for dirpath, _dirnames, filenames in os.walk(root):
                for name in filenames:
                    if name.lower().endswith(".bsa"):
                        files.append(os.path.join(dirpath, name))

            # Sorted so a rebuild is deterministic, and so the "first wins"
            # tie-break does not depend on filesystem enumeration order.
            files.sort()
            for f in files:
                key = os.path.basename(f).lower()
                if len(key) == 0:
                    continue
                if key in self._by_name:
                    self._ambiguous.add(key)
                    continue
                self._by_name[key] = f
