using System;
using System.Collections.Generic;
using System.IO;

namespace AtomEditor.Core;

/// <summary>
/// Finds a <c>.bsa</c> by name, the way the engine does.
///
/// The engine resolves clips through a VFS name hash, not
/// by filesystem proximity -- and the same basename-first lookup is why a name collision is
/// dangerous (F7). Measured on the real install, "next to the .atom file" resolves only
/// <b>3 of 33</b> sampled references: <c>non_cp_atoms</c> holds 253 <c>.atom</c> and 0
/// <c>.bsa</c>, while <c>atoms/demon</c> holds 10 and 673 respectively.
///
/// So this indexes <b>basename -&gt; full path</b> across a configured root, lazily and
/// once, because a session tree is thousands of files.
///
/// A miss is not an error: <see cref="TryResolve"/> returning false is what keeps D002
/// inert rather than guessing a frame count.
/// </summary>
public sealed class BsaIndex
{
    private readonly Dictionary<string, string> _byName =
        new(StringComparer.OrdinalIgnoreCase);

    private readonly HashSet<string> _ambiguous = new(StringComparer.OrdinalIgnoreCase);
    private readonly List<string> _roots = new();

    private bool _built;

    /// <summary>Roots searched, in order. Empty means "no index" and every lookup misses.</summary>
    public IReadOnlyList<string> Roots => _roots;

    /// <summary>True when a scan has run. False means every lookup will miss.</summary>
    public bool IsBuilt => _built;

    /// <summary>Number of distinct basenames indexed.</summary>
    public int Count => _byName.Count;

    /// <summary>Adds a root. Does not invalidate the existing index.</summary>
    public void AddRoot(string root)
    {
        if (string.IsNullOrEmpty(root)) return;
        string full;
        try { full = Path.GetFullPath(root); }
        catch (ArgumentException) { return; }
        catch (NotSupportedException) { return; }
        catch (PathTooLongException) { return; }

        if (!_roots.Contains(full)) _roots.Add(full);
        _built = false;                 // a new root invalidates what we know
    }

    public void Clear()
    {
        _roots.Clear();
        _byName.Clear();
        _ambiguous.Clear();
        _built = false;
    }

    /// <summary>
    /// Resolves a clip reference to a file on disk.
    ///
    /// <paramref name="atomDirectory"/> is tried first because it is free and is the right
    /// answer for author-side layouts. The index is only consulted after that.
    /// </summary>
    public bool TryResolve(string reference, string? atomDirectory, out string path)
    {
        path = "";
        if (string.IsNullOrEmpty(reference)) return false;

        string name = reference.Replace('\\', '/');
        int slash = name.LastIndexOf('/');
        string bare = slash >= 0 ? name.Substring(slash + 1) : name;
        if (bare.Length == 0) return false;

        if (!string.IsNullOrEmpty(atomDirectory))
        {
            try
            {
                string local = Path.Combine(atomDirectory, bare.Replace('/', Path.DirectorySeparatorChar));
                if (File.Exists(local)) { path = local; return true; }
            }
            catch (ArgumentException) { /* an invalid path is just a miss */ }
            catch (IOException) { }
        }

        EnsureBuilt();
        return _byName.TryGetValue(bare, out path!);
    }

    /// <summary>
    /// True when the basename exists in more than one directory. The engine would pick one
    /// (basename first, F7); surfacing it lets the UI warn instead of silently binding the
    /// wrong clip.
    /// </summary>
    public bool IsAmbiguous(string bareName)
    {
        EnsureBuilt();
        return _ambiguous.Contains(bareName);
    }

    private void EnsureBuilt()
    {
        if (_built) return;
        _built = true;
        _byName.Clear();
        _ambiguous.Clear();

        foreach (string root in _roots)
        {
            if (!Directory.Exists(root)) continue;

            string[] files;
            try { files = Directory.GetFiles(root, "*.bsa", SearchOption.AllDirectories); }
            catch (UnauthorizedAccessException) { continue; }
            catch (IOException) { continue; }

            // Sorted so a rebuild is deterministic, and so the "first wins" tie-break does
            // not depend on filesystem enumeration order.
            Array.Sort(files, StringComparer.Ordinal);

            foreach (string f in files)
            {
                string name = Path.GetFileName(f);
                if (name.Length == 0) continue;

                if (_byName.ContainsKey(name)) { _ambiguous.Add(name); continue; }
                _byName[name] = f;
            }
        }
    }
}
