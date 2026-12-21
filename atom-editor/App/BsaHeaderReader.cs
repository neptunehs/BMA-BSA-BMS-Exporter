using System;
using System.IO;

namespace AtomEditor.App;

/// <summary>
/// Minimal BSA frame-count reader, so the editor can flag @-event triggers that can
/// never fire.
///
/// frame_count lives at offset +0x08 of the BSA header. The editor never writes BSA.
/// </summary>
internal static class BsaHeaderReader
{
    internal const int FrameCountOffset = 0x08;

    /// <summary>Frame count, or -1 when the file cannot be read as a BSA.</summary>
    internal static int FrameCount(string path)
    {
        try
        {
            using (FileStream fs = File.OpenRead(path))
            using (BinaryReader br = new BinaryReader(fs))
            {
                if (br.ReadBytes(4).Length < 4) return -1;

                fs.Position = FrameCountOffset;
                int nf = br.ReadInt32();

                // Sanity gate: a nonsense value must never be reported as a frame
                // count, because that would make D002 emit a false "never fires".
                if (nf <= 0 || nf > 100000) return -1;
                return nf;
            }
        }
        catch (IOException) { return -1; }
        catch (UnauthorizedAccessException) { return -1; }
        catch (ArgumentException) { return -1; }
    }
}
