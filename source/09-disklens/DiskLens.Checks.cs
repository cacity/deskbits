using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;

namespace DiskLens {
    public static class Checks {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateHardLinkW(string link, string existing, IntPtr security);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        [return: MarshalAs(UnmanagedType.U1)]
        static extern bool CreateSymbolicLinkW(string link, string target, uint flags);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool RemoveDirectoryW(string path);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool DeviceIoControl(Microsoft.Win32.SafeHandles.SafeFileHandle file, uint code, IntPtr input, uint inputSize, IntPtr output, uint outputSize, out uint returned, IntPtr overlapped);
        static List<string> report;
        static void Assert(bool condition, string name) { if (!condition) throw new Exception(name); report.Add("PASS " + name); }
        public static int Run() {
            report = new List<string>();
            string work = Path.GetFullPath(Path.Combine(Path.GetTempPath(), "DiskLens-check-" + Guid.NewGuid().ToString("N")));
            string output = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "verification", "checks.txt");
            string link = Path.Combine(work, "cycle-link");
            Directory.CreateDirectory(work);
            try {
                string unicode = Path.Combine(work, "中文目录"); Directory.CreateDirectory(unicode);
                string original = Path.Combine(work, "original.bin"); File.WriteAllBytes(original, new byte[1024 * 1024]);
                File.WriteAllBytes(Path.Combine(work, "notes.txt"), new byte[333]);
                Assert(CreateHardLinkW(Path.Combine(unicode, "shared.bin"), original, IntPtr.Zero), "fixture hardlink creation");
                var entries = new List<Entry>(); Native.Enumerate(work, CancellationToken.None, entries.Add, delegate { throw new Exception("Unexpected fallback on NTFS"); });
                Assert(entries.Any(x => x.Name == "中文目录" && x.Directory), "native directory structure and unicode offsets");
                Entry nativeFile = entries.Single(x => x.Name == "original.bin");
                Assert(nativeFile.Logical == 1024 * 1024 && nativeFile.Id != 0, "native size and nonzero file identity");
                var shared = new List<Entry>(); Native.Enumerate(unicode, CancellationToken.None, shared.Add, delegate { });
                Assert(shared.Single().Id == nativeFile.Id, "file identity shared across hardlink paths");
                var result = new Scanner().Run(work, CancellationToken.None, null);
                Assert(result.FileCount == 3 && result.Root.Files == 3, "scan includes all file references");
                Assert(result.Root.Logical == 2L * 1024 * 1024 + 333, "logical sizes retain both hardlink paths");
                long allocated = Native.StandardAllocation(original) + Native.StandardAllocation(Path.Combine(work, "notes.txt"));
                Assert(result.Deduplicated && result.Root.Allocated == allocated, "allocated sizes deduplicate hardlinks against filesystem evidence");
                Assert(result.Root.Shared == 1024 * 1024, "shared references tracked separately");
                Assert(result.Types[".bin"][0] == 2 && result.Types.Values.Sum(x => x[2]) == result.Root.Allocated, "file-type totals agree with tree");
                Assert(result.Root.Children().Sum(x => x.Allocated) == result.Root.Allocated, "treemap children conserve allocated totals");
                Assert(result.Root.Children().Sum(x => x.Logical) == result.Root.Logical, "treemap children conserve logical totals");
                string snapshot = Path.Combine(work, "result.dlens"); Snapshot.Save(result, snapshot); var loaded = Snapshot.Load(snapshot);
                Assert(loaded.Root.Allocated == result.Root.Allocated && loaded.Root.Logical == result.Root.Logical && loaded.Root.Files == 3, "compressed snapshot roundtrip");
                Assert(loaded.Root.Directories.Single().FullPath == unicode && loaded.LargeFiles.Any(x => x.FullPath.EndsWith("shared.bin")), "snapshot restores navigation paths and large-file parents");
                Snapshot.Save(result, snapshot); Assert(Snapshot.Load(snapshot).FileCount == 3, "atomic snapshot replacement");
                string empty = Path.Combine(work, "empty"); Directory.CreateDirectory(empty);
                var emptyResult = new Scanner().Run(empty, CancellationToken.None, null);
                Assert(emptyResult.Root.Files == 0 && emptyResult.ErrorCount == 0, "empty directory is a successful zero result");
                var cancel = new CancellationTokenSource(); cancel.Cancel(); var partial = new Scanner().Run(work, cancel.Token, null);
                Assert(partial.Partial && partial.FileCount == 0, "cancel marks incomplete results explicitly");
                string sparse = Path.Combine(work, "sparse.bin");
                using (var file = new FileStream(sparse, FileMode.Create, FileAccess.ReadWrite)) {
                    uint returned;
                    Assert(DeviceIoControl(file.SafeFileHandle, 0x900C4, IntPtr.Zero, 0, IntPtr.Zero, 0, out returned, IntPtr.Zero), "sparse fixture creation");
                    file.SetLength(100L * 1024 * 1024);
                }
                var sparseEntries = new List<Entry>(); Native.Enumerate(work, CancellationToken.None, sparseEntries.Add, delegate { });
                Assert(sparseEntries.Single(x => x.Name == "sparse.bin").Logical == 100L * 1024 * 1024 && Native.CompressedSize(sparse) == 0, "sparse logical size differs from physical allocation");
                var sparseResult = new Scanner().Run(work, CancellationToken.None, null);
                Assert(sparseResult.Root.Logical > 100L * 1024 * 1024 && sparseResult.Root.Allocated < 5L * 1024 * 1024, "scanner uses allocated bytes for sparse file");
                if (CreateSymbolicLinkW(link, work, 3)) {
                    var linked = new Scanner().Run(work, CancellationToken.None, null);
                    Assert(linked.Skipped == 1 && !linked.Root.Directories.Any(x => x.Name == "cycle-link"), "directory link cycle is not followed");
                    Assert(RemoveDirectoryW(link), "remove test link itself before fixture cleanup");
                } else report.Add("SKIP directory symlink fixture unavailable for current Windows privileges");
                var random = new Random(42);
                for (int trial = 0; trial < 30; trial++) {
                    var nodes = Enumerable.Range(0, 1 + trial * 3).Select(i => new Node { Name = "n" + i, Logical = random.Next(1, 10000), Allocated = random.Next(1, 10000) }).ToList();
                    var area = new Rect(0, 0, 700 + trial, 370 + trial);
                    var tiles = TreemapLayout.Arrange(nodes, area, trial % 2 == 0);
                    if (Math.Abs(tiles.Sum(x => x.Rect.Width * x.Rect.Height) - area.Width * area.Height) > 0.01) throw new Exception("layout area lost");
                    foreach (var tile in tiles) if (tile.Rect.Left < -0.001 || tile.Rect.Top < -0.001 || tile.Rect.Right > area.Right + 0.001 || tile.Rect.Bottom > area.Bottom + 0.001) throw new Exception("layout outside bounds");
                    for (int i = 0; i < tiles.Count; i++) for (int j = i + 1; j < tiles.Count; j++) {
                        Rect intersect = Rect.Intersect(tiles[i].Rect, tiles[j].Rect);
                        if (!intersect.IsEmpty && intersect.Width * intersect.Height > 0.01) throw new Exception("layout overlaps");
                    }
                }
                Assert(true, "30 varied treemaps conserve area, remain in bounds, and do not overlap");
                Assert(TreemapLayout.Arrange(new[] { new Node { Logical = 0 } }, new Rect(0, 0, 100, 100), false).Count == 0, "zero values do not generate invalid rectangles");
                Assert(TreemapLayout.Arrange(new[] { new Node { Logical = 1 } }, new Rect(0, 0, 0, 100), false).Count == 0, "zero viewport is safe");
                // Exercise the actual WPF controls and rendering without touching user's files.
                var application = new System.Windows.Application();
                var window = new MainWindow { WindowStartupLocation = WindowStartupLocation.Manual, Left = -20000, Top = -20000, ShowActivated = false, ShowInTaskbar = false };
                window.Show(); window.ApplyResult(result); window.UpdateLayout();
                Assert(window.IsVisible && window.Content is System.Windows.Controls.Grid, "native WPF window loads real scanner result");
                var mapField = typeof(MainWindow).GetField("map", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic);
                var map = (TreemapView)mapField.GetValue(window);
                Assert(map.Root == result.Root && map.TileCount > 0, "actual treemap creates visible data tiles");
                var navigate = typeof(MainWindow).GetMethod("Navigate", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic);
                navigate.Invoke(window, new object[] { result.Root.Directories.Single() });
                Assert(map.Root.FullPath == unicode, "directory drill-down switches actual treemap root");
                typeof(MainWindow).GetMethod("GoUp", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic).Invoke(window, null);
                Assert(map.Root == result.Root, "up navigation returns to scanned root");
                var metric = (System.Windows.Controls.ComboBox)typeof(MainWindow).GetField("metric", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic).GetValue(window);
                metric.SelectedIndex = 1;
                Assert(!map.Disk, "metric selector switches logical versus allocated area");
                Action redraw = delegate { window.UpdateLayout(); var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap((int)map.ActualWidth, (int)map.ActualHeight, 96, 96, System.Windows.Media.PixelFormats.Pbgra32); bitmap.Render(map); };
                redraw();
                var flags = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic;
                var mapTiles = (List<Tile>)typeof(TreemapView).GetField("hits", flags).GetValue(map);
                var bounds = mapTiles.Select(x => x.Rect).ToArray();
                Assert(mapTiles.Any(x => x.Level > 0), "privacy fixture includes nested treemap tiles");
                var table = (System.Windows.Controls.DataGrid)typeof(MainWindow).GetField("table", flags).GetValue(window);
                var pathBox = (System.Windows.Controls.TextBox)typeof(MainWindow).GetField("path", flags).GetValue(window);
                string realPath = pathBox.Text;
                long originalSize = result.Root.Logical;
                var filterBox = (System.Windows.Controls.TextBox)typeof(MainWindow).GetField("filter", flags).GetValue(window);
                filterBox.Text = "中文目录";
                int filteredCount = table.Items.Count;
                var hoverTip = (System.Windows.Controls.ToolTip)typeof(TreemapView).GetField("hoverTip", flags).GetValue(map);
                var scopeTip = (System.Windows.Controls.ToolTip)typeof(MainWindow).GetField("scopeTip", flags).GetValue(window);
                hoverTip.Content = unicode; hoverTip.IsOpen = true; scopeTip.IsOpen = true;
                window.SetLabelMode(LabelMode.Hidden); redraw();
                Assert(!hoverTip.IsOpen && hoverTip.Content == null && !scopeTip.IsOpen && !scopeTip.Content.ToString().Contains(work), "switching privacy closes and scrubs already-open hover and scope tooltips");
                Assert(filteredCount == 1 && table.Items.Count == filteredCount && filterBox.Text == "中文目录", "privacy retains active filter and its result while hiding query text");
                Assert(table.Items.Cast<Row>().All(x => x.Name == "" && !x.Path.Contains(work)) && map.Labels.Name(result.Root) == "", "hidden mode removes names from map and list without leaking paths");
                Assert(mapTiles.Select(x => x.Rect).SequenceEqual(bounds), "hidden mode preserves every tile rectangle and nested level");
                Assert(pathBox.Visibility == Visibility.Hidden && pathBox.Text == realPath, "privacy hides scan input while preserving real scan target");
                foreach (string field in new[] { "scope", "detailPath", "privatePath" }) {
                    object control = typeof(MainWindow).GetField(field, flags).GetValue(window);
                    string text = control is System.Windows.Controls.TextBlock ? ((System.Windows.Controls.TextBlock)control).Text : ((System.Windows.Controls.TextBox)control).Text;
                    Assert(!text.Contains(work) && !text.Contains("中文目录"), "hidden chrome masks " + field);
                }
                foreach (string field in new[] { "drives", "filter", "status" }) Assert(((UIElement)typeof(MainWindow).GetField(field, flags).GetValue(window)).Visibility == Visibility.Hidden, "privacy hides sensitive " + field);
                Assert(!map.Describe(result.Root.Directories.Single()).Contains(unicode), "hidden hover does not reveal original path");
                window.SetLabelMode(LabelMode.Random); redraw();
                var dir = result.Root.Directories.Single(); string alias = map.Labels.Name(dir);
                Assert(alias.StartsWith("目录 ") && alias == map.Labels.Name(dir) && table.Items.Cast<Row>().Any(x => x.Node == dir && x.Name.Contains(alias)), "random labels stay consistent across tree and list");
                Assert(mapTiles.Select(x => x.Rect).SequenceEqual(bounds) && result.Root.Logical == originalSize && dir.FullPath == unicode, "random labels preserve layout, data and actual filesystem paths");
                Assert(!map.Describe(dir).Contains(unicode) && map.Describe(dir).Contains(alias), "random hover uses the same anonymous label");
                var tabButtons = (System.Windows.Controls.Button[])typeof(MainWindow).GetField("tabs", flags).GetValue(window);
                filterBox.Text = "";
                tabButtons[2].RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                Assert(table.Items.Cast<Row>().All(x => x.Name.StartsWith("类型 ") && !x.Name.Contains(".bin")), "file-type tab masks original extensions in random mode");
                tabButtons[1].RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                Assert(table.Items.Cast<Row>().All(x => !x.Name.Contains(".bin") && !x.Path.Contains(work)), "largest-files tab masks names and paths in random mode");
                tabButtons[0].RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                var groupA = new Node { Name = "其余文件", Parent = dir, IsGroup = true };
                var groupB = new Node { Name = "其余文件", Parent = dir, IsGroup = true };
                Assert(map.Labels.Name(groupA) == map.Labels.Name(groupB), "recreated aggregate nodes keep their anonymous labels");
                var renew = (System.Windows.Controls.Button)typeof(MainWindow).GetField("renewLabels", flags).GetValue(window);
                renew.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                Assert(map.Labels.Name(dir) != alias && table.Items.Cast<Row>().Any(x => x.Node == dir && x.Name.Contains(map.Labels.Name(dir))), "renew button replaces aliases in all views");
                navigate.Invoke(window, new object[] { dir });
                Assert(map.Root == dir && !((System.Windows.Controls.TextBlock)typeof(MainWindow).GetField("scope", flags).GetValue(window)).Text.Contains(unicode), "anonymous directory navigation keeps scope private");
                window.SetLabelMode(LabelMode.Normal);
                Assert(pathBox.Visibility == Visibility.Visible && pathBox.Text == realPath && map.Labels.Name(dir) == dir.Name && map.Describe(dir).Contains(unicode), "normal mode restores names and paths without modifying scan target");
                // Resolve locations against live fixture paths, including shell-sensitive names.
                string specialPath = Path.Combine(work, "目录 with spaces, (测试)"); Directory.CreateDirectory(specialPath);
                string specialFile = Path.Combine(specialPath, "file, with spaces.bin"); File.WriteAllBytes(specialFile, new byte[1]);
                var specialDirectory = new Node { Name = specialPath, IsDirectory = true };
                var specialNode = new Node { Name = Path.GetFileName(specialFile), Parent = specialDirectory };
                var location = ExplorerLocation.Resolve(specialNode);
                Assert(location.Folder == specialPath && location.File == specialFile && !location.UsedAncestor, "file location preserves Unicode, spaces, commas and parentheses without command-line quoting");
                Assert(ExplorerLocation.Resolve(specialDirectory).Folder == specialPath && ExplorerLocation.Resolve(specialDirectory).File == null, "directory action opens the directory itself");
                var driveRoot = new Node { Name = Path.GetPathRoot(work), IsDirectory = true };
                Assert(ExplorerLocation.Resolve(driveRoot).Folder == driveRoot.Name, "drive-root location preserves trailing directory separator");
                var group = new Node { Name = "其余文件", Parent = specialDirectory, IsGroup = true };
                Assert(ExplorerLocation.Resolve(group).Folder == specialPath && ExplorerLocation.Resolve(group).File == null, "aggregate block opens its real containing directory");
                var missingFile = new Node { Name = "missing.bin", Parent = specialDirectory };
                Assert(ExplorerLocation.Resolve(missingFile).Folder == specialPath && ExplorerLocation.Resolve(missingFile).FileMissing, "missing snapshot file still resolves its existing parent directory");
                var missingDirectory = new Node { Name = "removed", Parent = specialDirectory, IsDirectory = true };
                var nestedMissing = new Node { Name = "also-removed", Parent = missingDirectory, IsDirectory = true };
                var fallback = ExplorerLocation.Resolve(new Node { Name = "old.bin", Parent = nestedMissing });
                Assert(fallback.Folder == specialPath && fallback.File == null && fallback.UsedAncestor, "removed nested directories fall back to the nearest existing ancestor");
                char absentDrive = Enumerable.Range('D', 23).Select(x => (char)x).FirstOrDefault(x => !DriveInfo.GetDrives().Any(d => char.ToUpperInvariant(d.Name[0]) == x));
                if (absentDrive != '\0') {
                    bool unavailable = false;
                    try { ExplorerLocation.Resolve(new Node { Name = absentDrive + @":\removed", IsDirectory = true }); } catch (DirectoryNotFoundException) { unavailable = true; }
                    Assert(unavailable, "disconnected volume reports unavailable instead of opening an unrelated default folder");
                } else report.Add("SKIP no unused drive letter for disconnected-volume fixture");
                Assert(table.Columns.Count == 4 && table.Columns[3] is System.Windows.Controls.DataGridTemplateColumn, "directory and large-file rows expose a direct open-directory column");
                tabButtons[2].RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                Assert(table.Columns[3].Visibility == Visibility.Collapsed && table.Items.Cast<Row>().All(x => !x.CanOpen), "extension summaries have no misleading directory action");
                tabButtons[1].RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
                var targetFile = result.LargeFiles.Single(x => x.FullPath == Path.Combine(unicode, "shared.bin"));
                table.SelectedItem = table.Items.Cast<Row>().Single(x => x.Node == targetFile);
                window.SetLabelMode(LabelMode.Random);
                table.SelectedItem = table.Items.Cast<Row>().Single(x => x.Node == targetFile);
                ((System.Windows.Controls.MenuItem)table.ContextMenu.Items[1]).RaiseEvent(new RoutedEventArgs(System.Windows.Controls.MenuItem.ClickEvent));
                Assert(map.Root.FullPath == unicode && (int)typeof(MainWindow).GetField("tab", flags).GetValue(window) == 0, "largest-file context action switches to its directory in the treemap");
                Assert(map.Selected != null && map.Selected.FullPath == targetFile.FullPath && table.SelectedItem is Row && ((Row)table.SelectedItem).Node.FullPath == targetFile.FullPath, "directory location highlights the matching file in map and directory list");
                Assert(!((System.Windows.Controls.TextBox)typeof(MainWindow).GetField("detailPath", flags).GetValue(window)).Text.Contains(unicode), "locating a large file preserves screenshot privacy");
                window.Close();
                report.Add("SUCCESS " + report.Count(x => x.StartsWith("PASS")) + " checks");
                File.WriteAllLines(output, report); return 0;
            } catch (Exception ex) { report.Add("FAIL " + ex); File.WriteAllLines(output, report); return 1; }
            finally {
                // Only the unique test directory created above may be removed.
                string tempRoot = Path.GetFullPath(Path.GetTempPath()).TrimEnd('\\') + "\\";
                if (work.StartsWith(tempRoot + "DiskLens-check-", StringComparison.OrdinalIgnoreCase) && work.Length > tempRoot.Length + 30) {
                    if ((File.GetAttributes(work) & FileAttributes.ReparsePoint) == 0) {
                        RemoveDirectoryW(link);
                        Directory.Delete(work, true);
                    }
                }
            }
        }
    }
}
