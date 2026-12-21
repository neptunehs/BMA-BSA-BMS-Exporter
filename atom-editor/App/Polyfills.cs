// Polyfills required to compile Core/Rules/Generated (written for net8.0) under
// .NET Framework 4.8. See the atom-editor design notes.
//
// Two gaps between net8.0 and net48 that this file closes:
//   1. ImplicitUsings — net48 SDK-style projects get no global usings at all.
//   2. IsExternalInit  — C# 9 'init'-only setters and 'required' members need this
//      type, which only exists in .NET 5+ BCL.

// ---- (1) global usings -------------------------------------------------
global using System;
global using System.Collections.Generic;
global using System.IO;
global using System.Linq;
global using System.Text;

// ---- (2) IsExternalInit ------------------------------------------------
namespace System.Runtime.CompilerServices
{

    /// <summary>
    /// Marker type the C# compiler requires for `init` accessors. Standard
    /// netstandard/netfx shim.
    /// </summary>
    internal static class IsExternalInit
    {
    }

    /// <summary>
    /// Emitted by the compiler for `required` members. .NET 5+ has it in the BCL;
    /// net48 does not, so it is declared here.
    /// </summary>
    [AttributeUsage(AttributeTargets.Class | AttributeTargets.Struct | AttributeTargets.Field |
                    AttributeTargets.Property, AllowMultiple = false, Inherited = false)]
    internal sealed class RequiredMemberAttribute : Attribute
    {
        public RequiredMemberAttribute() { }
    }

    /// <summary>
    /// Emitted by the compiler alongside <see cref="RequiredMemberAttribute"/>.
    /// </summary>
    [AttributeUsage(AttributeTargets.All, AllowMultiple = true, Inherited = false)]
    internal sealed class CompilerFeatureRequiredAttribute : Attribute
    {
        public CompilerFeatureRequiredAttribute(string featureName) { FeatureName = featureName; }
        public string FeatureName { get; }
        public bool IsOptional { get; set; }
        public const string RefStructs = nameof(RefStructs);
        public const string RequiredMembers = nameof(RequiredMembers);
    }
}

// ---- (3) Index / Range -------------------------------------------------
// C# 8 range syntax (s[1..], s[..^1]) needs these. Only one call site in Core/
// uses it (AtomDocument.cs:183); declaring the types keeps that code readable
// instead of rewriting it to Substring for the sake of the target framework.
namespace System
{

    /// <summary>Compiler support for index-from-end (^1).</summary>
    internal readonly struct Index
    {
        private readonly int _value;
        public Index(int value, bool fromEnd = false)
        {
            if (value < 0) throw new ArgumentOutOfRangeException(nameof(value));
            _value = fromEnd ? ~value : value;
        }

        private Index(int value) { _value = value; }

        public static Index Start { get { return new Index(0); } }
        public static Index End { get { return new Index(~0); } }

        public int Value
        {
            get
            {
                if (_value < 0) return ~_value;
                return _value;
            }
        }

        public bool IsFromEnd { get { return _value < 0; } }

        public static Index FromStart(int value)
        {
            if (value < 0) throw new ArgumentOutOfRangeException(nameof(value));
            return new Index(value);
        }

        public static Index FromEnd(int value)
        {
            if (value < 0) throw new ArgumentOutOfRangeException(nameof(value));
            return new Index(~value);
        }

        public int GetOffset(int length) => _value < 0 ? _value + length + 1 : _value;

        public static implicit operator Index(int value) => FromStart(value);
    }

    /// <summary>Compiler support for range syntax (s[1..3]).</summary>
    internal readonly struct Range
    {
        public Index Start { get; }
        public Index End { get; }

        public Range(Index start, Index end) { Start = start; End = end; }

        public static Range StartAt(Index start) => new Range(start, Index.End);
        public static Range EndAt(Index end) => new Range(Index.Start, end);
        public static Range All => new Range(Index.Start, Index.End);
        public int GetOffsetAndLength(int length)
        {
            int start = Start.IsFromEnd ? length - Start.Value : Start.Value;
            int end = End.IsFromEnd ? length - End.Value : End.Value;
            if ((uint)end > (uint)length || (uint)start > (uint)end)
                throw new ArgumentOutOfRangeException(nameof(length));
            return start | (end - start);
        }
    }
}

namespace System.Runtime.CompilerServices
{
    /// <summary>Compiler support for index/range pattern matching.</summary>
    internal static class IndexOperator
    {
        public static int GetOffset(System.Index index, int length) => index.GetOffset(length);
    }
}
