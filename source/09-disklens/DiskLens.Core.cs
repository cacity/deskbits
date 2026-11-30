using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32.SafeHandles;

namespace DiskLens {
    public sealed class Node {
        public string Name;
        public Node Parent;
        public bool IsDirectory, IsGroup, Unreadable;
        public long Logical, Allocated, Files, Shared;
        public long DirectLogical, DirectAllocated, DirectFiles, DirectShared;
        public List<Node> DirectLarge = new List<Node>();
        public List<Node> Directories = new List<Node>();
        public string FullPath { get { return Parent == null ? Name : Path.Combine(Parent.FullPath, Name); } }
        public long Size(bool disk) { return disk ? Allocated : Logical; }
        public List<Node> Children() {
            var list = new List<Node>(Directories);
            list.AddRange(DirectLarge);
            long logical = DirectLogical - DirectLarge.Sum(x => x.Logical);
            long allocated = DirectAllocated - DirectLarge.Sum(x => x.Allocated);
            long count = DirectFiles - DirectLarge.Count;
            if (count > 0) list.Add(new Node { Name = "其余文件 · " + count.ToString("N0") + " 项", Parent = this,
                IsGroup = true, Logical = Math.Max(0, logical), Allocated = Math.Max(0, allocated), Files = count });
            return list;
        }
    }
    public sealed class ScanProgress {
        public long Files, Directories, Logical, Allocated;
        public int Errors, Skipped;
        public string Current;
        public double Seconds;
    }
    public sealed class ScanResult {
        public Node Root;
        public List<Node> LargeFiles = new List<Node>();
        public List<string> Errors = new List<string>();
        public Dictionary<string, long[]> Types = new Dictionary<string, long[]>(StringComparer.OrdinalIgnoreCase);
        public DateTime ScannedAt;
        public double Seconds;
        public long FileCount, DirectoryCount;
        public int ErrorCount, Skipped, AllocationUnknown;
        public bool Partial, Deduplicated;
        public long Capacity, Free;
        public string Volume;
    }
    public sealed class Entry {
        public string Name;
        public long Logical, Allocated;
        public ulong Id;
        public uint Attributes;
        public bool AllocationKnown = true;
        public bool Directory { get { return (Attributes & 16) != 0; } }
        public bool Reparse { get { return (Attributes & 0x400) != 0; } }
    }
    public static class Native {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandleEx(SafeFileHandle handle, int info, IntPtr buffer, uint size);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetCompressedFileSizeW(string path, out uint high);
        [DllImport("kernel32.dll", EntryPoint = "SetLastError")]
        static extern void ResetError(uint error);
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct FindData {
            public uint Attr;
            public System.Runtime.InteropServices.ComTypes.FILETIME Created, Accessed, Written;
            public uint High, Low, Reserved0, Reserved1;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string ShortName;
        }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr FindFirstFileW(string name, out FindData data);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool FindNextFileW(IntPtr handle, out FindData data);
        [DllImport("kernel32.dll")] static extern bool FindClose(IntPtr handle);
        public static string LongPath(string path) {
            if (path.StartsWith(@"\\?\")) return path;
            if (path.StartsWith(@"\\")) return @"\\?\UNC\" + path.Substring(2);
            return @"\\?\" + path;
        }
        public static long CompressedSize(string path) {
            uint high; ResetError(0);
            uint low = GetCompressedFileSizeW(LongPath(path), out high);
            if (low == uint.MaxValue && Marshal.GetLastWin32Error() != 0) return -1;
            return (long)(((ulong)high << 32) | low);
        }
        public static long StandardAllocation(string path) {
            using (var handle = CreateFileW(LongPath(path), 0, 7, IntPtr.Zero, 3, 0x00200000, IntPtr.Zero)) {
                if (handle.IsInvalid) return -1;
                IntPtr buffer = Marshal.AllocHGlobal(24);
                try { return GetFileInformationByHandleEx(handle, 1, buffer, 24) ? Math.Max(0, Marshal.ReadInt64(buffer)) : -1; }
                finally { Marshal.FreeHGlobal(buffer); }
            }
        }
        public static void Enumerate(string path, CancellationToken token, Action<Entry> receive, Action fallback) {
            using (var directory = CreateFileW(LongPath(path), 1, 7, IntPtr.Zero, 3, 0x02000000 | 0x00200000, IntPtr.Zero)) {
                if (directory.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                IntPtr buffer = Marshal.AllocHGlobal(65536);
                try {
                    bool first = true;
                    while (!token.IsCancellationRequested) {
                        if (!GetFileInformationByHandleEx(directory, 10, buffer, 65536)) {
                            int error = Marshal.GetLastWin32Error();
                            if (error == 18 || error == 38) return;
                            if (first && (error == 1 || error == 50 || error == 87 || error == 124)) {
                                fallback(); EnumerateFallback(path, token, receive); return;
                            }
                            throw new Win32Exception(error);
                        }
                        first = false;
                        int offset = 0;
                        while (!token.IsCancellationRequested) {
                            if (offset < 0 || offset + 104 > 65536) throw new InvalidDataException("目录元数据边界无效。");
                            IntPtr at = IntPtr.Add(buffer, offset);
                            int next = Marshal.ReadInt32(at, 0), bytes = Marshal.ReadInt32(at, 60);
                            if (bytes < 0 || bytes % 2 != 0 || offset + 104 + bytes > 65536) throw new InvalidDataException("目录名称长度无效。");
                            string name = Marshal.PtrToStringUni(IntPtr.Add(at, 104), bytes / 2);
                            if (name != "." && name != "..") receive(new Entry {
                                Name = name, Logical = Math.Max(0, Marshal.ReadInt64(at, 40)),
                                Allocated = Math.Max(0, Marshal.ReadInt64(at, 48)),
                                Attributes = unchecked((uint)Marshal.ReadInt32(at, 56)), Id = unchecked((ulong)Marshal.ReadInt64(at, 96)) });
                            if (next == 0) break;
                            if (next < 104 || next % 8 != 0) throw new InvalidDataException("目录元数据偏移无效。");
                            offset += next;
                        }
                    }
                } finally { Marshal.FreeHGlobal(buffer); }
            }
        }
        static void EnumerateFallback(string path, CancellationToken token, Action<Entry> receive) {
            FindData data;
            IntPtr handle = FindFirstFileW(LongPath(Path.Combine(path, "*")), out data);
            if (handle == new IntPtr(-1)) {
                int error = Marshal.GetLastWin32Error();
                if (error == 2 || error == 18) return;
                throw new Win32Exception(error);
            }
            try {
                do {
                    if (token.IsCancellationRequested) return;
                    if (data.Name == "." || data.Name == "..") continue;
                    long logical = (long)(((ulong)data.High << 32) | data.Low);
                    long allocated = 0;
                    bool known = true;
                    if ((data.Attr & (16 | 0x400)) == 0) {
                        allocated = (data.Attr & (0x800 | 0x200)) != 0 ? CompressedSize(Path.Combine(path, data.Name)) : StandardAllocation(Path.Combine(path, data.Name));
                        known = allocated >= 0; if (!known) allocated = 0;
                    }
                    receive(new Entry { Name = data.Name, Logical = logical, Allocated = allocated,
                        Attributes = data.Attr, Id = 0, AllocationKnown = known });
                } while (FindNextFileW(handle, out data));
                int error = Marshal.GetLastWin32Error();
                if (error != 18) throw new Win32Exception(error);
            } finally { FindClose(handle); }
        }
    }
    public sealed class Scanner {
        public ScanResult Run(string path, CancellationToken token, Action<ScanProgress> progress) {
            path = Path.GetFullPath(path);
            if ((File.GetAttributes(Native.LongPath(path)) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("请选择文件夹的真实路径，不扫描链接目标。");
            var watch = Stopwatch.StartNew(); var result = new ScanResult();
            result.Root = new Node { Name = path, IsDirectory = true };
            result.ScannedAt = DateTime.Now;
            try {
                var drive = new DriveInfo(Path.GetPathRoot(path));
                result.Capacity = drive.TotalSize; result.Free = drive.AvailableFreeSpace;
                result.Volume = drive.Name + " " + drive.VolumeLabel;
                result.Deduplicated = drive.DriveFormat == "NTFS";
            } catch { result.Deduplicated = false; }
            var seen = new HashSet<ulong>(); var pending = new Stack<Node>();
            var all = new List<Node>(); pending.Push(result.Root);
            long logicalTotal = 0, allocatedTotal = 0; double nextProgress = 0;
            Action<Node> keepLarge = file => {
                if (result.LargeFiles.Count < 500 || file.Logical > result.LargeFiles[result.LargeFiles.Count - 1].Logical) {
                    int at = result.LargeFiles.BinarySearch(file, Comparer<Node>.Create((a,b) => b.Logical.CompareTo(a.Logical)));
                    if (at < 0) at = ~at;
                    result.LargeFiles.Insert(at, file);
                    if (result.LargeFiles.Count > 500) result.LargeFiles.RemoveAt(500);
                }
            };
            while (pending.Count > 0 && !token.IsCancellationRequested) {
                Node current = pending.Pop(); all.Add(current); result.DirectoryCount++;
                string directoryPath = current.FullPath;
                try {
                    Native.Enumerate(directoryPath, token, entry => {
                        if (entry.Reparse) { result.Skipped++; return; }
                        if (entry.Directory) {
                            var node = new Node { Name = entry.Name, Parent = current, IsDirectory = true };
                            current.Directories.Add(node); pending.Push(node); return;
                        }
                        bool duplicate = false;
                        if (result.Deduplicated && entry.Id != 0) duplicate = !seen.Add(entry.Id);
                        if (result.Deduplicated && entry.Id == 0) result.AllocationUnknown++;
                        long allocated = duplicate ? 0 : entry.Allocated;
                        if (!duplicate && (entry.Attributes & (0x800 | 0x200)) != 0) {
                            long precise = Native.CompressedSize(Path.Combine(directoryPath, entry.Name));
                            if (precise >= 0) allocated = precise; else result.AllocationUnknown++;
                        }
                        if (!entry.AllocationKnown) result.AllocationUnknown++;
                        result.FileCount++; logicalTotal += entry.Logical; allocatedTotal += allocated;
                        current.DirectFiles++; current.DirectLogical += entry.Logical; current.DirectAllocated += allocated;
                        if (duplicate) current.DirectShared += entry.Logical;
                        string extension = Path.GetExtension(entry.Name).ToLowerInvariant();
                        if (extension.Length > 20) extension = "(其他)";
                        if (extension == "") extension = "(无扩展名)";
                        long[] type;
                        if (!result.Types.TryGetValue(extension, out type)) result.Types[extension] = type = new long[3];
                        type[0]++; type[1] += entry.Logical; type[2] += allocated;
                        bool localKeep = entry.Logical >= 65536 && (current.DirectLarge.Count < 8 || entry.Logical > current.DirectLarge[current.DirectLarge.Count - 1].Logical);
                        bool globalKeep = result.LargeFiles.Count < 500 || entry.Logical > result.LargeFiles[result.LargeFiles.Count - 1].Logical;
                        if (localKeep || globalKeep) {
                            var file = new Node { Name = entry.Name, Parent = current, Logical = entry.Logical, Allocated = allocated, Files = 1, Shared = duplicate ? entry.Logical : 0 };
                            if (localKeep) {
                                current.DirectLarge.Add(file); current.DirectLarge.Sort((a,b) => b.Logical.CompareTo(a.Logical));
                                if (current.DirectLarge.Count > 8) current.DirectLarge.RemoveAt(8);
                            }
                            if (globalKeep) keepLarge(file);
                        }
                        if (watch.Elapsed.TotalSeconds >= nextProgress && progress != null) {
                            nextProgress = watch.Elapsed.TotalSeconds + 0.25;
                            progress(new ScanProgress { Files = result.FileCount, Directories = result.DirectoryCount, Logical = logicalTotal,
                                Allocated = allocatedTotal, Errors = result.ErrorCount, Skipped = result.Skipped, Current = directoryPath, Seconds = watch.Elapsed.TotalSeconds });
                        }
                    }, () => { result.Deduplicated = false; });
                } catch (Exception ex) {
                    if (!(ex is IOException) && !(ex is Win32Exception) && !(ex is UnauthorizedAccessException) && !(ex is ArgumentException)) throw;
                    current.Unreadable = true; result.ErrorCount++;
                    if (result.Errors.Count < 200) result.Errors.Add(directoryPath + "  —  " + ex.Message);
                }
            }
            // Post-order totals, including zero/unvisited children when cancelled.
            for (int i = all.Count - 1; i >= 0; i--) {
                Node node = all[i]; node.Logical += node.DirectLogical; node.Allocated += node.DirectAllocated;
                node.Files += node.DirectFiles; node.Shared += node.DirectShared;
                if (node.Parent != null) { node.Parent.Logical += node.Logical; node.Parent.Allocated += node.Allocated;
                    node.Parent.Files += node.Files; node.Parent.Shared += node.Shared; }
            }
            result.Partial = token.IsCancellationRequested;
            result.Seconds = watch.Elapsed.TotalSeconds;
            return result;
        }
    }
    public static class Snapshot {
        const int Version = 1;
        public static void Save(ScanResult result, string path) {
            string temp = path + ".tmp";
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            try {
                using (var stream = File.Create(temp)) using (var zip = new GZipStream(stream, CompressionMode.Compress))
                using (var writer = new BinaryWriter(zip)) {
                    writer.Write("DeskBits.DiskLens"); writer.Write(Version); writer.Write(result.ScannedAt.ToBinary());
                    writer.Write(result.Seconds); writer.Write(result.FileCount); writer.Write(result.DirectoryCount);
                    writer.Write(result.ErrorCount); writer.Write(result.Skipped); writer.Write(result.AllocationUnknown);
                    writer.Write(result.Partial); writer.Write(result.Deduplicated); writer.Write(result.Capacity); writer.Write(result.Free); writer.Write(result.Volume ?? "");
                    var nodes = new List<Node>(); var stack = new Stack<Node>(); stack.Push(result.Root);
                    var indexes = new Dictionary<Node,int>();
                    while (stack.Count > 0) { Node node = stack.Pop(); indexes[node] = nodes.Count; nodes.Add(node); foreach (var child in node.Directories) stack.Push(child); }
                    writer.Write(nodes.Count);
                    foreach (var node in nodes) {
                        writer.Write(node.Parent == null ? -1 : indexes[node.Parent]); writer.Write(node.Name); writer.Write(node.Unreadable);
                        writer.Write(node.Logical); writer.Write(node.Allocated); writer.Write(node.Files); writer.Write(node.Shared);
                        writer.Write(node.DirectLogical); writer.Write(node.DirectAllocated); writer.Write(node.DirectFiles); writer.Write(node.DirectShared);
                        writer.Write(node.DirectLarge.Count); foreach (var file in node.DirectLarge) WriteFile(writer, file);
                    }
                    writer.Write(result.LargeFiles.Count);
                    foreach (var file in result.LargeFiles) { writer.Write(indexes[file.Parent]); WriteFile(writer, file); }
                    writer.Write(result.Types.Count); foreach (var pair in result.Types) { writer.Write(pair.Key); foreach (var v in pair.Value) writer.Write(v); }
                    writer.Write(result.Errors.Count); foreach (var error in result.Errors) writer.Write(error);
                }
                if (File.Exists(path)) File.Replace(temp, path, null); else File.Move(temp, path);
            } finally { if (File.Exists(temp)) File.Delete(temp); }
        }
        static void WriteFile(BinaryWriter writer, Node file) { writer.Write(file.Name); writer.Write(file.Logical); writer.Write(file.Allocated); writer.Write(file.Shared); }
        static Node ReadFile(BinaryReader reader, Node parent) { return new Node { Name = reader.ReadString(), Parent = parent, Logical = reader.ReadInt64(), Allocated = reader.ReadInt64(), Shared = reader.ReadInt64(), Files = 1 }; }
        public static ScanResult Load(string path) {
            using (var stream = File.OpenRead(path)) using (var zip = new GZipStream(stream, CompressionMode.Decompress))
            using (var reader = new BinaryReader(zip)) {
                if (reader.ReadString() != "DeskBits.DiskLens" || reader.ReadInt32() != Version) throw new InvalidDataException("无法识别此扫描快照。");
                var result = new ScanResult { ScannedAt = DateTime.FromBinary(reader.ReadInt64()), Seconds = reader.ReadDouble(),
                    FileCount = reader.ReadInt64(), DirectoryCount = reader.ReadInt64(), ErrorCount = reader.ReadInt32(),
                    Skipped = reader.ReadInt32(), AllocationUnknown = reader.ReadInt32(), Partial = reader.ReadBoolean(),
                    Deduplicated = reader.ReadBoolean(), Capacity = reader.ReadInt64(), Free = reader.ReadInt64(), Volume = reader.ReadString() };
                int count = reader.ReadInt32(); if (count < 1 || count > 5000000) throw new InvalidDataException("快照目录数量无效。");
                var nodes = new List<Node>();
                for (int i = 0; i < count; i++) {
                    int parent = reader.ReadInt32(); if (parent < -1 || parent >= i || (i != 0 && parent < 0)) throw new InvalidDataException("快照层级无效。");
                    var node = new Node { Parent = parent < 0 ? null : nodes[parent], Name = reader.ReadString(), IsDirectory = true, Unreadable = reader.ReadBoolean(),
                        Logical = reader.ReadInt64(), Allocated = reader.ReadInt64(), Files = reader.ReadInt64(), Shared = reader.ReadInt64(),
                        DirectLogical = reader.ReadInt64(), DirectAllocated = reader.ReadInt64(), DirectFiles = reader.ReadInt64(), DirectShared = reader.ReadInt64() };
                    if (i == 0) result.Root = node; else node.Parent.Directories.Add(node); nodes.Add(node);
                    int files = reader.ReadInt32(); if (files < 0 || files > 8) throw new InvalidDataException("快照文件数量无效。");
                    for (int j = 0; j < files; j++) node.DirectLarge.Add(ReadFile(reader, node));
                }
                int large = reader.ReadInt32(); if (large < 0 || large > 500) throw new InvalidDataException("大文件数量无效。");
                for (int i = 0; i < large; i++) { int index = reader.ReadInt32(); if (index < 0 || index >= nodes.Count) throw new InvalidDataException(); result.LargeFiles.Add(ReadFile(reader, nodes[index])); }
                int types = reader.ReadInt32(); if (types < 0 || types > 100000) throw new InvalidDataException();
                for (int i = 0; i < types; i++) result.Types[reader.ReadString()] = new long[] { reader.ReadInt64(), reader.ReadInt64(), reader.ReadInt64() };
                int errors = reader.ReadInt32(); if (errors < 0 || errors > 200) throw new InvalidDataException();
                for (int i = 0; i < errors; i++) result.Errors.Add(reader.ReadString());
                return result;
            }
        }
    }
}
