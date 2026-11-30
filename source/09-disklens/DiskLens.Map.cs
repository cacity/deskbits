using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace DiskLens {
    public enum LabelMode { Normal, Hidden, Random }
    // Presentation only: scan nodes, paths and saved snapshots retain their real names.
    public sealed class LabelDisplay {
        public LabelMode Mode;
        readonly Dictionary<string, string> aliases = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        readonly HashSet<string> issued = new HashSet<string>();
        public void Renew() { aliases.Clear(); }
        public string Value(string key, string kind, string original) {
            if (Mode == LabelMode.Normal) return original;
            if (Mode == LabelMode.Hidden) return "";
            string identity = kind + "|" + key, label;
            if (!aliases.TryGetValue(identity, out label)) {
                do { label = kind + " " + Guid.NewGuid().ToString("N").Substring(0, 6).ToUpperInvariant(); } while (!issued.Add(label));
                aliases[identity] = label;
            }
            return label;
        }
        public string Name(Node node) { return Value(node.FullPath, node.IsDirectory ? "目录" : node.IsGroup ? "合并" : "文件", node.Name); }
        public string Path(Node node) { return Mode == LabelMode.Normal ? (node.IsGroup ? node.Parent.FullPath : node.FullPath) : Mode == LabelMode.Hidden ? "名称与路径已隐藏" : Name(node.IsGroup ? node.Parent : node); }
    }
    public sealed class Tile {
        public Node Node;
        public Rect Rect;
        public int Level;
    }
    public static class TreemapLayout {
        public static List<Tile> Arrange(IEnumerable<Node> nodes, Rect area, bool disk) {
            var values = nodes.Where(x => x.Size(disk) > 0).OrderByDescending(x => x.Size(disk)).ToList();
            var tiles = new List<Tile>();
            if (values.Count == 0 || area.Width <= 0 || area.Height <= 0) return tiles;
            double total = values.Sum(x => (double)x.Size(disk));
            double scale = area.Width * area.Height / total;
            var row = new List<Node>(); int index = 0;
            while (index < values.Count) {
                Node next = values[index];
                double shortSide = Math.Min(area.Width, area.Height);
                var candidate = new List<Node>(row); candidate.Add(next);
                if (row.Count == 0 || Worst(candidate, scale, shortSide, disk) <= Worst(row, scale, shortSide, disk)) {
                    row.Add(next); index++;
                } else { area = Place(row, area, scale, disk, tiles); row.Clear(); }
            }
            if (row.Count > 0) Place(row, area, scale, disk, tiles);
            return tiles;
        }
        static double Worst(List<Node> row, double scale, double side, bool disk) {
            if (row.Count == 0 || side <= 0) return double.MaxValue;
            double sum = row.Sum(x => x.Size(disk) * scale), min = row.Min(x => x.Size(disk) * scale), max = row.Max(x => x.Size(disk) * scale);
            return Math.Max(side * side * max / (sum * sum), sum * sum / (side * side * min));
        }
        static Rect Place(List<Node> row, Rect area, double scale, bool disk, List<Tile> result) {
            double sum = row.Sum(x => x.Size(disk) * scale);
            if (area.Width >= area.Height) {
                double width = Math.Min(area.Width, sum / Math.Max(area.Height, 0.000001)), y = area.Y;
                for (int i = 0; i < row.Count; i++) {
                    double height = i == row.Count - 1 ? area.Bottom - y : row[i].Size(disk) * scale / Math.Max(width, 0.000001);
                    result.Add(new Tile { Node = row[i], Rect = new Rect(area.X, y, Math.Max(0, width), Math.Max(0, height)) }); y += height;
                }
                return new Rect(area.X + width, area.Y, Math.Max(0, area.Width - width), area.Height);
            }
            double h = Math.Min(area.Height, sum / Math.Max(area.Width, 0.000001)), position = area.X;
            for (int i = 0; i < row.Count; i++) {
                double width = i == row.Count - 1 ? area.Right - position : row[i].Size(disk) * scale / Math.Max(h, 0.000001);
                result.Add(new Tile { Node = row[i], Rect = new Rect(position, area.Y, Math.Max(0, width), Math.Max(0, h)) }); position += width;
            }
            return new Rect(area.X, area.Y + h, area.Width, Math.Max(0, area.Height - h));
        }
    }
    public sealed class TreemapView : FrameworkElement {
        public Node Root, Selected;
        public bool Disk = true;
        public int Depth = 3;
        public LabelDisplay Labels = new LabelDisplay();
        readonly List<Tile> hits = new List<Tile>();
        readonly System.Windows.Controls.ToolTip hoverTip = new System.Windows.Controls.ToolTip();
        Tile hover;
        public Action<Node> SelectNode, EnterNode;
        public Action<Node> ContextNode;
        public Action GoUp;
        public int TileCount { get { return hits.Count; } }
        static readonly string[] Palette = { "#3C9CB0", "#587BC7", "#B77B4B", "#598F79", "#9D73B3", "#B2A050", "#4B94BB", "#AE6F82", "#5C9699", "#857CC0", "#AC905B", "#698BB0" };
        public TreemapView() {
            ClipToBounds = true; Focusable = true; Cursor = Cursors.Hand;
            MouseMove += delegate(object sender, MouseEventArgs e) {
                var point = e.GetPosition(this); Tile found = null;
                for (int i = hits.Count - 1; i >= 0; i--) if (hits[i].Rect.Contains(point)) { found = hits[i]; break; }
                if (hover != found) {
                    hover = found;
                    hoverTip.Content = found == null ? null : Describe(found.Node);
                    if (found == null) hoverTip.IsOpen = false;
                    ToolTip = found == null ? null : hoverTip;
                    InvalidateVisual();
                }
            };
            MouseLeave += delegate { hover = null; hoverTip.IsOpen = false; ToolTip = null; InvalidateVisual(); };
            MouseDown += delegate(object sender, MouseButtonEventArgs e) {
                if (e.ChangedButton == MouseButton.XButton1) { if (GoUp != null) GoUp(); return; }
                if (e.ChangedButton != MouseButton.Left && e.ChangedButton != MouseButton.Right) return;
                var point = e.GetPosition(this); Node node = null;
                for (int i = hits.Count - 1; i >= 0; i--) if (hits[i].Rect.Contains(point)) { node = hits[i].Node; break; }
                if (node == null) return;
                Selected = node; if (SelectNode != null) SelectNode(node); InvalidateVisual();
                if (e.ChangedButton == MouseButton.Right) { if (ContextNode != null) ContextNode(node); e.Handled = true; }
                else if (e.ClickCount == 2 && node.IsDirectory && EnterNode != null) EnterNode(node);
            };
            SizeChanged += delegate { InvalidateVisual(); };
        }
        public string Describe(Node node) {
            return Labels.Path(node) + "\n占用 " + Format.Bytes(node.Allocated) + "   文件大小 " + Format.Bytes(node.Logical) + "\n" + node.Files.ToString("N0") + " 个文件" + (node.IsGroup ? "\n小文件已合并。" : "") + (node.Shared > 0 ? "\n包含共享硬链接，释放空间需另行核验。" : "");
        }
        public void RefreshLabels() {
            hoverTip.IsOpen = false; hoverTip.Content = null;
            var tip = ToolTip as System.Windows.Controls.ToolTip;
            if (tip != null) tip.IsOpen = false;
            System.Windows.Controls.ToolTipService.SetIsEnabled(this, false);
            ToolTip = null; hover = null;
            System.Windows.Controls.ToolTipService.SetIsEnabled(this, true);
            InvalidateVisual();
        }
        public static Brush Brush(string value) { var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(value); brush.Freeze(); return brush; }
        static Brush NodeColor(Node node, int level) {
            uint hash = 2166136261;
            string value = node.IsDirectory ? node.Name : System.IO.Path.GetExtension(node.Name).ToLowerInvariant();
            foreach (char c in value) hash = (hash ^ c) * 16777619;
            var color = (Color)ColorConverter.ConvertFromString(node.IsGroup ? "#586574" : Palette[hash % Palette.Length]);
            double factor = Math.Pow(0.87, level);
            return new SolidColorBrush(Color.FromRgb((byte)(color.R * factor), (byte)(color.G * factor), (byte)(color.B * factor)));
        }
        protected override void OnRender(DrawingContext dc) {
            base.OnRender(dc); hits.Clear();
            dc.DrawRoundedRectangle(Brush("#101821"), null, new Rect(0, 0, Math.Max(0, ActualWidth), Math.Max(0, ActualHeight)), 8, 8);
            if (Root == null || Root.Size(Disk) == 0) {
                Text(dc, Root == null ? "选择磁盘，开始观察空间分布" : "当前目录没有可显示的占用", new Rect(24, Math.Max(20, ActualHeight / 2 - 30), Math.Max(0, ActualWidth - 48), 36), 18, Brush("#8293A5"));
                Text(dc, Root == null ? "扫描只读取文件信息 · 矩形越大，占用越多" : "可切换“文件大小”查看零分配文件，或检查扫描范围。", new Rect(24, Math.Max(60, ActualHeight / 2 + 10), Math.Max(0, ActualWidth - 48), 50), 12, Brush("#637487")); return;
            }
            DrawChildren(dc, Root, new Rect(5, 5, Math.Max(0, ActualWidth - 10), Math.Max(0, ActualHeight - 10)), 0);
        }
        void DrawChildren(DrawingContext dc, Node root, Rect area, int level) {
            var children = root.Children().Where(x => x.Size(Disk) > 0).OrderByDescending(x => x.Size(Disk)).ToList();
            if (children.Count > 100) {
                var small = children.Skip(99).ToList(); children = children.Take(99).ToList();
                children.Add(new Node { Name = "其余 " + small.Count + " 项", Parent = root, IsGroup = true,
                    Logical = small.Sum(x => x.Logical), Allocated = small.Sum(x => x.Allocated), Files = small.Sum(x => x.Files) });
            }
            foreach (var tile in TreemapLayout.Arrange(children, area, Disk)) {
                Rect r = tile.Rect; if (r.Width < 1 || r.Height < 1) continue;
                r = new Rect(r.X + 1, r.Y + 1, Math.Max(0, r.Width - 2), Math.Max(0, r.Height - 2));
                tile.Rect = r; tile.Level = level; hits.Add(tile);
                bool selected = Selected == tile.Node || (Selected != null && !tile.Node.IsGroup && Selected.FullPath == tile.Node.FullPath);
                bool hovered = hover != null && hover.Node == tile.Node;
                dc.DrawRoundedRectangle(NodeColor(tile.Node, level), new Pen(selected ? Brush("#FFE3A4") : hovered ? Brush("#C1D7E5") : Brush("#18232D"), selected ? 2.5 : 1), r, 3, 3);
                bool nested = level + 1 < Depth && tile.Node.IsDirectory && r.Width > 115 && r.Height > 85 && tile.Node.Children().Any(x => x.Size(Disk) > 0);
                if (r.Width > 58 && r.Height > 22) {
                    string title = Labels.Name(tile.Node);
                    Text(dc, title, new Rect(r.X + 9, r.Y + 6, Math.Max(0, r.Width - 18 - (nested ? Math.Min(100, r.Width / 3) : 0)), 22), level == 0 ? 13 : 11, Brush("#FFFFFF"));
                    if (nested) {
                        Text(dc, Format.Bytes(tile.Node.Size(Disk)), new Rect(r.Right - Math.Min(100, r.Width / 3), r.Y + 7, Math.Max(0, Math.Min(95, r.Width / 3) - 6), 18), 10, Brush("#E1EAF0"), true);
                        DrawChildren(dc, tile.Node, new Rect(r.X + 4, r.Y + 31, Math.Max(0, r.Width - 8), Math.Max(0, r.Height - 35)), level + 1);
                    } else if (r.Height > 49) {
                        string share = root.Size(Disk) > 0 ? (100.0 * tile.Node.Size(Disk) / root.Size(Disk)).ToString("0.0") + "%" : "";
                        Text(dc, Format.Bytes(tile.Node.Size(Disk)) + "  ·  " + share, new Rect(r.X + 9, r.Y + 31, Math.Max(0, r.Width - 18), 23), 11, Brush("#E3EDF2"));
                    }
                }
            }
        }
        public static void Text(DrawingContext dc, string text, Rect area, double size, Brush color, bool right = false) {
            if (area.Width < 2 || area.Height < 2) return;
            var formatted = new FormattedText(text ?? "", CultureInfo.CurrentCulture, FlowDirection.LeftToRight,
                new Typeface("Microsoft YaHei UI"), size, color, 1.0);
            formatted.MaxTextWidth = Math.Max(1, area.Width); formatted.MaxTextHeight = Math.Max(1, area.Height);
            formatted.Trimming = TextTrimming.CharacterEllipsis;
            if (right) formatted.TextAlignment = TextAlignment.Right;
            dc.PushClip(new RectangleGeometry(area)); dc.DrawText(formatted, area.TopLeft); dc.Pop();
        }
    }
    public static class Format {
        public static string Bytes(long value) {
            string[] units = { "B", "KiB", "MiB", "GiB", "TiB" }; double v = Math.Max(0, value); int i = 0;
            while (v >= 1024 && i < units.Length - 1) { v /= 1024; i++; }
            return v.ToString(i == 0 ? "N0" : "0.0") + " " + units[i];
        }
    }
}
