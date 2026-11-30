using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Data;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Microsoft.Win32;

namespace DiskLens {
    public sealed class Row {
        public Node Node;
        public string Name { get; set; }
        public string Size { get; set; }
        public string Logical { get; set; }
        public string Percent { get; set; }
        public string Count { get; set; }
        public string Path { get; set; }
        public bool CanOpen { get { return Node != null; } }
    }
    public sealed class LocationTarget {
        public string Folder, File;
        public bool UsedAncestor, FileMissing;
    }
    public static class ExplorerLocation {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        static extern int SHParseDisplayName(string name, IntPtr binding, out IntPtr pidl, uint attributes, out uint resultAttributes);
        [DllImport("shell32.dll")]
        static extern IntPtr ILFindLastID(IntPtr pidl);
        [DllImport("shell32.dll")]
        static extern int SHOpenFolderAndSelectItems(IntPtr folder, uint count, [MarshalAs(UnmanagedType.LPArray, SizeParamIndex = 1)] IntPtr[] children, uint flags);
        public static LocationTarget Resolve(Node node) {
            if (node == null) throw new InvalidOperationException("请先选择文件或文件夹。");
            Node item = node.IsGroup ? node.Parent : node;
            if (item == null) throw new InvalidOperationException("此项目没有可打开的目录。");
            string requested = System.IO.Path.GetFullPath(item.IsDirectory ? item.FullPath : System.IO.Path.GetDirectoryName(item.FullPath));
            string folder = requested;
            while (!Directory.Exists(Native.LongPath(folder))) {
                var parent = Directory.GetParent(folder);
                if (parent == null) throw new DirectoryNotFoundException("目录已不存在或不可访问。请确认磁盘已连接，或重新扫描更新结果。");
                folder = parent.FullName;
            }
            bool ancestor = !string.Equals(folder.TrimEnd('\\'), requested.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase);
            bool existingFile = !item.IsDirectory && !ancestor && System.IO.File.Exists(Native.LongPath(item.FullPath));
            return new LocationTarget { Folder = folder, File = existingFile ? item.FullPath : null, UsedAncestor = ancestor, FileMissing = !item.IsDirectory && !existingFile };
        }
        // Use shell item identifiers instead of Explorer command-line parsing. A file is selected, never executed.
        public static bool Open(LocationTarget target) {
            IntPtr folder = IntPtr.Zero, file = IntPtr.Zero; uint attributes;
            try {
                Marshal.ThrowExceptionForHR(SHParseDisplayName(target.Folder, IntPtr.Zero, out folder, 0, out attributes));
                if (target.File != null && SHParseDisplayName(target.File, IntPtr.Zero, out file, 0, out attributes) >= 0) {
                    if (SHOpenFolderAndSelectItems(folder, 1, new[] { ILFindLastID(file) }, 0) >= 0) return true;
                }
                Marshal.ThrowExceptionForHR(SHOpenFolderAndSelectItems(folder, 0, null, 0));
                return false;
            } finally { if (file != IntPtr.Zero) Marshal.FreeCoTaskMem(file); if (folder != IntPtr.Zero) Marshal.FreeCoTaskMem(folder); }
        }
    }
    public sealed class MainWindow : Window {
        public static readonly string Home = AppDomain.CurrentDomain.BaseDirectory;
        public static readonly string Data = System.IO.Path.Combine(Home, "data");
        readonly TreemapView map = new TreemapView();
        readonly ComboBox drives = new ComboBox(), metric = new ComboBox(), depth = new ComboBox();
        readonly ComboBox labelMode = new ComboBox();
        readonly LabelDisplay labels = new LabelDisplay();
        readonly TextBlock privatePath = Txt("", 12, "#94A5B6"), privateDrive = Txt("磁盘名称已隐藏", 12, "#94A5B6"), privateStatus = Txt("截图隐私已开启 · 名称及路径已遮蔽；空间数值保持原样。", 12, "#79C9C3");
        readonly Button renewLabels;
        readonly ToolTip scopeTip = new ToolTip();
        readonly TextBox path = new TextBox(), filter = new TextBox(), detailPath = new TextBox();
        readonly TextBlock status = Txt("选择磁盘或文件夹，开始扫描。", 12, "#94A5B6");
        readonly TextBlock scope = Txt("尚未扫描", 14, "#E4EDF4"), stamp = Txt("本地扫描 · 无需联网", 11, "#8194A6");
        readonly TextBlock selection = Txt("点击矩形或列表项目查看详情", 13, "#C9D6E2");
        readonly TextBlock note = Txt("共享硬链接只计一次，归属首次扫描到的路径；目录占用不代表移动后能释放的空间。", 11, "#8A9AA9");
        readonly TextBlock capacity = Txt("—", 24, "#E5EDF4"), used = Txt("—", 24, "#E5EDF4"), scanned = Txt("—", 24, "#79C9C3"), free = Txt("—", 24, "#E8BA72");
        readonly TextBlock listLabel = Txt("目录排名", 13, "#CFDDE8");
        readonly Button scan, cancel, up, rootButton, errors;
        readonly DataGrid table = new DataGrid();
        readonly ProgressBar progress = new ProgressBar { Height = 3, Minimum = 0, Maximum = 100, Value = 0, Foreground = B("#64C4BC"), Background = B("#26313D"), BorderThickness = new Thickness(0) };
        readonly DispatcherTimer progressTimer = new DispatcherTimer();
        readonly Button[] tabs = new Button[3];
        CancellationTokenSource cancellation;
        volatile ScanProgress latestProgress;
        ScanResult result;
        Node current, selected;
        int tab;
        bool busy, closing, openingLocation;
        List<Row> rows = new List<Row>();
        public bool Disk { get { return metric.SelectedIndex == 0; } }
        public MainWindow() {
            Title = "磁盘透镜 · DiskLens"; Width = 1400; Height = 900; MinWidth = 1060; MinHeight = 700;
            WindowStartupLocation = WindowStartupLocation.CenterScreen; Background = B("#0C121A"); Foreground = B("#DCE7EF");
            FontFamily = new FontFamily("Microsoft YaHei UI"); FontSize = 12;
            try { Icon = BitmapFrame.Create(new Uri(System.IO.Path.Combine(Home, "disklens.ico"))); } catch { }
            Resources.Add(typeof(Button), ButtonStyle());
            var main = new Grid { Margin = new Thickness(25, 20, 25, 16) };
            for (int i = 0; i < 8; i++) main.RowDefinitions.Add(new RowDefinition { Height = i == 5 ? new GridLength(1, GridUnitType.Star) : GridLength.Auto });
            Content = main;
            var header = new DockPanel { Margin = new Thickness(0, 0, 0, 19) };
            var brand = new StackPanel(); brand.Children.Add(Txt("磁盘透镜", 25, "#F0F4F7"));
            brand.Children.Add(Txt("DISKLENS   /   把空间，看清楚", 10, "#738B9C"));
            var headerActions = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            headerActions.Children.Add(Btn("打开快照", LoadDialog)); headerActions.Children.Add(Btn("保存快照", SaveDialog)); headerActions.Children.Add(Btn("导出列表", ExportCsv));
            var help = Btn("使用说明", ShowHelp); headerActions.Children.Add(help);
            DockPanel.SetDock(headerActions, Dock.Right); header.Children.Add(headerActions); header.Children.Add(brand); main.Children.Add(header);
            var toolbar = new Grid { Margin = new Thickness(0, 0, 0, 16) };
            toolbar.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(230) }); toolbar.ColumnDefinitions.Add(new ColumnDefinition());
            toolbar.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            drives.MinHeight = 36; drives.Margin = new Thickness(0, 0, 10, 0); drives.Background = Brushes.White; drives.Foreground = B("#18232C");
            drives.SelectionChanged += delegate { if (drives.SelectedItem is ComboBoxItem) path.Text = (string)((ComboBoxItem)drives.SelectedItem).Tag; };
            toolbar.Children.Add(drives);
            path.MinHeight = 36; path.Padding = new Thickness(10, 7, 10, 6); path.Background = B("#17212D"); path.Foreground = B("#D9E5ED"); path.BorderBrush = B("#304151");
            path.KeyDown += delegate(object s, KeyEventArgs e) { if (e.Key == Key.Enter) BeginScan(); };
            Grid.SetColumn(path, 1); toolbar.Children.Add(path);
            privatePath.Margin = new Thickness(10, 0, 0, 0); privatePath.TextTrimming = TextTrimming.CharacterEllipsis;
            Grid.SetColumn(privatePath, 1); toolbar.Children.Add(privatePath); toolbar.Children.Add(privateDrive);
            path.TextChanged += delegate { RefreshPrivatePath(); };
            var actions = new StackPanel { Orientation = Orientation.Horizontal };
            actions.Children.Add(Btn("选文件夹", PickFolder)); scan = Btn("开始扫描", BeginScan); scan.Background = B("#267B7D"); scan.Foreground = Brushes.White; actions.Children.Add(scan);
            cancel = Btn("取消", delegate { if (cancellation != null) cancellation.Cancel(); }); cancel.IsEnabled = false; actions.Children.Add(cancel);
            Grid.SetColumn(actions, 2); toolbar.Children.Add(actions); Put(main, toolbar, 1);
            var cards = new UniformGrid { Columns = 4, Margin = new Thickness(0, 0, 0, 16) };
            cards.Children.Add(Card("磁盘总容量", capacity)); cards.Children.Add(Card("磁盘已使用", used)); cards.Children.Add(Card("已扫描占用 · 去重", scanned)); cards.Children.Add(Card("磁盘可用", free)); Put(main, cards, 2);
            var navigator = new DockPanel { Margin = new Thickness(0, 0, 0, 12) };
            var privacyActions = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            privacyActions.Children.Add(Txt("截图标签", 11, "#91A7B7"));
            labelMode.Items.Add("正常名称"); labelMode.Items.Add("隐藏名称"); labelMode.Items.Add("随机标签"); labelMode.Width = 110; labelMode.Margin = new Thickness(8, 0, 0, 0); labelMode.Foreground = B("#18232C");
            labelMode.ToolTip = "同步遮蔽方块、列表、路径栏和悬停提示。仅影响显示，不更改文件名称。";
            privacyActions.Children.Add(labelMode); renewLabels = Btn("换一组", delegate { labels.Renew(); RefreshLabels(); }); renewLabels.Padding = new Thickness(9, 5, 9, 5); privacyActions.Children.Add(renewLabels);
            DockPanel.SetDock(privacyActions, Dock.Right); navigator.Children.Add(privacyActions);
            up = Btn("↑ 上一级", GoUp); rootButton = Btn("扫描根目录", delegate { if (result != null) Navigate(result.Root); });
            var navActions = new StackPanel { Orientation = Orientation.Horizontal }; navActions.Children.Add(up); navActions.Children.Add(rootButton);
            navigator.Children.Add(navActions); scope.Margin = new Thickness(15, 8, 0, 0); scope.TextTrimming = TextTrimming.CharacterEllipsis; scope.ToolTip = "当前浏览的扫描目录"; navigator.Children.Add(scope); Put(main, navigator, 3);
            var viewbar = new DockPanel { Margin = new Thickness(0, 0, 0, 9) };
            var views = new StackPanel { Orientation = Orientation.Horizontal };
            metric.Items.Add("占用空间（去重）"); metric.Items.Add("文件大小（含共享引用）"); metric.SelectedIndex = 0; metric.Width = 190; metric.Foreground = B("#18232C"); metric.Margin = new Thickness(8, 0, 15, 0);
            metric.SelectionChanged += delegate { if (current != null) { map.Disk = Disk; map.InvalidateVisual(); RefreshTable(); UpdateSelection(selected); } };
            depth.Items.Add("1 层"); depth.Items.Add("2 层"); depth.Items.Add("3 层"); depth.SelectedIndex = 2; depth.Width = 80; depth.Foreground = B("#18232C"); depth.Margin = new Thickness(8, 0, 0, 0);
            depth.SelectionChanged += delegate { map.Depth = depth.SelectedIndex + 1; map.InvalidateVisual(); };
            views.Children.Add(Txt("面积依据", 11, "#91A7B7")); views.Children.Add(metric); views.Children.Add(Txt("图表层级", 11, "#91A7B7")); views.Children.Add(depth);
            DockPanel.SetDock(views, Dock.Right); viewbar.Children.Add(views); viewbar.Children.Add(stamp); Put(main, viewbar, 4);
            var workspace = new Grid(); workspace.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(405), MinWidth = 310 });
            workspace.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(12) }); workspace.ColumnDefinitions.Add(new ColumnDefinition());
            var sidebar = new Grid(); sidebar.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); sidebar.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); sidebar.RowDefinitions.Add(new RowDefinition());
            var tabbar = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 8) };
            string[] tabLabels = { "目录", "大文件 TOP 500", "文件类型" };
            for (int i = 0; i < 3; i++) { int choice = i; tabs[i] = Btn(tabLabels[i], delegate { tab = choice; RefreshTable(); }); tabs[i].Padding = new Thickness(11, 6, 11, 6); tabbar.Children.Add(tabs[i]); }
            sidebar.Children.Add(tabbar);
            var search = new DockPanel { Margin = new Thickness(0, 0, 0, 8) }; search.Children.Add(Txt("筛选", 11, "#849BAD"));
            filter.Background = B("#17212D"); filter.Foreground = Foreground; filter.BorderBrush = B("#304151"); filter.Padding = new Thickness(7, 5, 7, 5); filter.Margin = new Thickness(8, 0, 0, 0); filter.ToolTip = "目录页筛选当前层；大文件页筛选整个扫描范围的 TOP 500。";
            filter.TextChanged += delegate { RefreshTable(); }; search.Children.Add(filter); Put(sidebar, search, 1);
            ConfigureTable(); Put(sidebar, table, 2); workspace.Children.Add(sidebar);
            var splitter = new GridSplitter { Width = 5, HorizontalAlignment = HorizontalAlignment.Center, Background = B("#273442"), ResizeDirection = GridResizeDirection.Columns, ResizeBehavior = GridResizeBehavior.PreviousAndNext };
            Grid.SetColumn(splitter, 1); workspace.Children.Add(splitter); Grid.SetColumn(map, 2); workspace.Children.Add(map); Put(main, workspace, 5);
            map.SelectNode = UpdateSelection; map.EnterNode = Navigate; map.GoUp = GoUp;
            map.ContextNode = delegate(Node node) { var menu = LocationMenu(delegate { return node; }); menu.PlacementTarget = map; menu.Placement = PlacementMode.MousePoint; menu.IsOpen = true; };
            var details = new Grid { Margin = new Thickness(0, 14, 0, 10) };
            details.ColumnDefinitions.Add(new ColumnDefinition()); details.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var detailsText = new StackPanel(); detailsText.Children.Add(selection);
            detailPath.IsReadOnly = true; detailPath.Background = Brushes.Transparent; detailPath.BorderThickness = new Thickness(0); detailPath.Foreground = B("#849BAC"); detailPath.FontSize = 11; detailPath.Padding = new Thickness(0); detailPath.Margin = new Thickness(0, 5, 0, 3); detailsText.Children.Add(detailPath);
            note.TextWrapping = TextWrapping.Wrap; detailsText.Children.Add(note); details.Children.Add(detailsText);
            var detailActions = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Top };
            var locate = Btn("图中定位", delegate { LocateNode(selected ?? current); }); locate.ToolTip = "跳转到所选文件的目录，在图表中继续分析。"; detailActions.Children.Add(locate);
            var open = Btn("打开目录", OpenSelected); open.ToolTip = "打开资源管理器；文件会在所在目录中被选中。"; detailActions.Children.Add(open); detailActions.Children.Add(Btn("复制路径", CopyPath));
            errors = Btn("扫描说明", ShowErrors); detailActions.Children.Add(errors); Grid.SetColumn(detailActions, 1); details.Children.Add(detailActions); Put(main, details, 6);
            var footer = new StackPanel(); footer.Children.Add(progress); status.Margin = new Thickness(0, 8, 0, 0); status.TextTrimming = TextTrimming.CharacterEllipsis;
            var statusArea = new Grid(); statusArea.Children.Add(status); privateStatus.Margin = status.Margin; statusArea.Children.Add(privateStatus); footer.Children.Add(statusArea); Put(main, footer, 7);
            progressTimer.Interval = TimeSpan.FromMilliseconds(400); progressTimer.Tick += delegate { RenderProgress(); };
            Closing += delegate { closing = true; if (cancellation != null) cancellation.Cancel(); progressTimer.Stop(); };
            PreviewKeyDown += delegate(object s, KeyEventArgs e) { if (e.Key == Key.Back && !(Keyboard.FocusedElement is TextBox)) GoUp(); if (e.Key == Key.F5) BeginScan(); };
            LoadDrives();
            map.Labels = labels;
            labelMode.SelectionChanged += delegate { labels.Mode = (LabelMode)labelMode.SelectedIndex; RefreshLabels(); };
            labelMode.SelectedIndex = 0;
        }
        public void SetLabelMode(LabelMode mode) { labelMode.SelectedIndex = (int)mode; }
        void RefreshPrivatePath() {
            privatePath.Text = labels.Mode == LabelMode.Random ? labels.Value(path.Text, "范围", path.Text) : "扫描路径已隐藏";
        }
        void RefreshLabels() {
            bool normal = labels.Mode == LabelMode.Normal;
            path.Visibility = drives.Visibility = filter.Visibility = status.Visibility = normal ? Visibility.Visible : Visibility.Hidden;
            privatePath.Visibility = privateDrive.Visibility = privateStatus.Visibility = normal ? Visibility.Collapsed : Visibility.Visible;
            renewLabels.IsEnabled = labels.Mode == LabelMode.Random;
            RefreshPrivatePath();
            scopeTip.IsOpen = false;
            if (current != null) { scope.Text = labels.Path(current); scopeTip.Content = scope.Text; scope.ToolTip = scopeTip; }
            RefreshTable(); UpdateSelection(selected ?? current); map.RefreshLabels();
        }
        static Brush B(string color) { return TreemapView.Brush(color); }
        static TextBlock Txt(string text, double size, string color) { return new TextBlock { Text = text, FontSize = size, Foreground = B(color), VerticalAlignment = VerticalAlignment.Center }; }
        static void Put(Grid grid, UIElement element, int row) { Grid.SetRow(element, row); grid.Children.Add(element); }
        static Style ButtonStyle() {
            var style = new Style(typeof(Button));
            style.Setters.Add(new Setter(Control.ForegroundProperty, B("#C5D6E2"))); style.Setters.Add(new Setter(Control.BackgroundProperty, B("#1D2B38")));
            style.Setters.Add(new Setter(Control.BorderBrushProperty, B("#324858"))); style.Setters.Add(new Setter(Control.BorderThicknessProperty, new Thickness(1)));
            style.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(12, 8, 12, 8))); style.Setters.Add(new Setter(FrameworkElement.MarginProperty, new Thickness(5, 0, 0, 0)));
            style.Setters.Add(new Setter(FrameworkElement.CursorProperty, Cursors.Hand));
            var template = new ControlTemplate(typeof(Button)); var border = new FrameworkElementFactory(typeof(Border));
            border.SetValue(Border.CornerRadiusProperty, new CornerRadius(5)); border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(Control.BackgroundProperty));
            border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(Control.BorderBrushProperty)); border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(Control.BorderThicknessProperty));
            var presenter = new FrameworkElementFactory(typeof(ContentPresenter)); presenter.SetValue(FrameworkElement.MarginProperty, new TemplateBindingExtension(Control.PaddingProperty));
            presenter.SetValue(FrameworkElement.HorizontalAlignmentProperty, HorizontalAlignment.Center); presenter.SetValue(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center); border.AppendChild(presenter); template.VisualTree = border;
            style.Setters.Add(new Setter(Control.TemplateProperty, template));
            var hover = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true }; hover.Setters.Add(new Setter(UIElement.OpacityProperty, 0.8)); style.Triggers.Add(hover);
            var disabled = new Trigger { Property = UIElement.IsEnabledProperty, Value = false }; disabled.Setters.Add(new Setter(UIElement.OpacityProperty, 0.35)); style.Triggers.Add(disabled); return style;
        }
        Button Btn(string text, Action action) { var button = new Button { Content = text }; button.Click += delegate { try { action(); } catch (Exception ex) { MessageBox.Show(this, ex.Message, "磁盘透镜", MessageBoxButton.OK, MessageBoxImage.Information); } }; return button; }
        static Border Card(string label, TextBlock value) {
            var stack = new StackPanel(); stack.Children.Add(Txt(label, 11, "#8198AB")); value.Margin = new Thickness(0, 7, 0, 0); stack.Children.Add(value);
            return new Border { Background = B("#141E29"), BorderBrush = B("#263746"), BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(7), Padding = new Thickness(17, 13, 17, 13), Margin = new Thickness(0, 0, 10, 0), Child = stack };
        }
        void ConfigureTable() {
            table.AutoGenerateColumns = false; table.IsReadOnly = true; table.SelectionMode = DataGridSelectionMode.Single;
            table.HeadersVisibility = DataGridHeadersVisibility.Column; table.RowHeaderWidth = 0; table.CanUserAddRows = false; table.CanUserDeleteRows = false;
            table.Background = B("#121C27"); table.Foreground = B("#CDDCE6"); table.BorderBrush = B("#293A49"); table.GridLinesVisibility = DataGridGridLinesVisibility.None;
            table.RowBackground = B("#121C27"); table.AlternatingRowBackground = B("#17222E"); table.RowHeight = 37;
            table.EnableRowVirtualization = true; table.EnableColumnVirtualization = true;
            ScrollViewer.SetVerticalScrollBarVisibility(table, ScrollBarVisibility.Visible);
            var cellStyle = new Style(typeof(DataGridCell)); cellStyle.Setters.Add(new Setter(Control.BorderThicknessProperty, new Thickness(0)));
            cellStyle.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(7, 7, 7, 7)));
            var selectedStyle = new Trigger { Property = DataGridCell.IsSelectedProperty, Value = true }; selectedStyle.Setters.Add(new Setter(Control.BackgroundProperty, B("#285060"))); selectedStyle.Setters.Add(new Setter(Control.ForegroundProperty, Brushes.White)); cellStyle.Triggers.Add(selectedStyle); table.CellStyle = cellStyle;
            var head = new Style(typeof(DataGridColumnHeader)); head.Setters.Add(new Setter(Control.BackgroundProperty, B("#223241"))); head.Setters.Add(new Setter(Control.ForegroundProperty, B("#9FB4C5"))); head.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(8, 9, 8, 9))); head.Setters.Add(new Setter(Control.BorderThicknessProperty, new Thickness(0))); table.ColumnHeaderStyle = head;
            AddColumn("名称", "Name", new DataGridLength(1, DataGridLengthUnitType.Star)); AddColumn("大小", "Size", new DataGridLength(94)); AddColumn("占比", "Percent", new DataGridLength(60));
            var openButton = new FrameworkElementFactory(typeof(Button));
            openButton.SetValue(ContentControl.ContentProperty, "打开"); openButton.SetValue(Control.PaddingProperty, new Thickness(5, 4, 5, 4)); openButton.SetValue(FrameworkElement.MarginProperty, new Thickness(2));
            openButton.SetValue(FrameworkElement.ToolTipProperty, "在资源管理器中打开目录，并选中文件"); openButton.SetBinding(UIElement.IsEnabledProperty, new Binding("CanOpen"));
            openButton.AddHandler(Button.ClickEvent, new RoutedEventHandler(delegate(object sender, RoutedEventArgs e) {
                var row = ((FrameworkElement)sender).DataContext as Row;
                if (row != null && row.Node != null) { table.SelectedItem = row; OpenNode(row.Node); } e.Handled = true;
            }));
            table.Columns.Add(new DataGridTemplateColumn { Header = "目录", Width = new DataGridLength(56), CellTemplate = new DataTemplate { VisualTree = openButton }, CanUserSort = false });
            table.SelectionChanged += delegate { var row = table.SelectedItem as Row; if (row != null && row.Node != null) { map.Selected = row.Node; map.InvalidateVisual(); UpdateSelection(row.Node); } };
            table.MouseDoubleClick += delegate(object sender, MouseButtonEventArgs e) {
                if (e.ChangedButton != MouseButton.Left || FindParent<Button>(e.OriginalSource as DependencyObject) != null) return;
                var container = ItemsControl.ContainerFromElement(table, e.OriginalSource as DependencyObject) as DataGridRow;
                var row = container == null ? null : container.Item as Row;
                if (row == null || row.Node == null) return; if (row.Node.IsDirectory) Navigate(row.Node); else OpenNode(row.Node);
            };
            table.ContextMenu = LocationMenu(delegate { var row = table.SelectedItem as Row; return row == null ? null : row.Node; });
            table.PreviewMouseRightButtonDown += delegate(object sender, MouseButtonEventArgs e) {
                var container = ItemsControl.ContainerFromElement(table, e.OriginalSource as DependencyObject) as DataGridRow;
                var row = container == null ? null : container.Item as Row;
                if (row == null || row.Node == null) { e.Handled = true; return; } table.SelectedItem = row;
            };
            table.ContextMenuOpening += delegate(object sender, ContextMenuEventArgs e) { var row = table.SelectedItem as Row; if (row == null || row.Node == null) e.Handled = true; };
            table.KeyDown += delegate(object sender, KeyEventArgs e) { if (e.Key == Key.Enter && (Keyboard.Modifiers & ModifierKeys.Control) != 0) { OpenSelected(); e.Handled = true; } };
        }
        static T FindParent<T>(DependencyObject item) where T : DependencyObject {
            while (item != null) { var match = item as T; if (match != null) return match; item = item is Visual ? VisualTreeHelper.GetParent(item) : LogicalTreeHelper.GetParent(item); } return null;
        }
        ContextMenu LocationMenu(Func<Node> getNode) {
            var menu = new ContextMenu();
            var open = new MenuItem { Header = "打开目录（资源管理器）" }; open.Click += delegate { OpenNode(getNode()); }; menu.Items.Add(open);
            var locate = new MenuItem { Header = "在图中定位所在目录" }; locate.Click += delegate { LocateNode(getNode()); }; menu.Items.Add(locate);
            var copy = new MenuItem { Header = "复制真实路径" }; copy.Click += delegate { CopyNodePath(getNode()); }; menu.Items.Add(copy);
            return menu;
        }
        void AddColumn(string name, string binding, DataGridLength width) {
            var style = new Style(typeof(TextBlock)); style.Setters.Add(new Setter(TextBlock.TextTrimmingProperty, TextTrimming.CharacterEllipsis)); style.Setters.Add(new Setter(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center));
            table.Columns.Add(new DataGridTextColumn { Header = name, Binding = new Binding(binding), Width = width, ElementStyle = style });
        }
        void LoadDrives() {
            foreach (var drive in DriveInfo.GetDrives()) {
                try { if (drive.IsReady && (drive.DriveType == DriveType.Fixed || drive.DriveType == DriveType.Removable)) drives.Items.Add(new ComboBoxItem { Content = drive.Name + "  " + drive.VolumeLabel + "  ·  余 " + Format.Bytes(drive.AvailableFreeSpace), Tag = drive.Name }); } catch { }
            }
            if (drives.Items.Count > 0) drives.SelectedIndex = 0;
        }
        void PickFolder() {
            if (busy) return;
            using (var picker = new System.Windows.Forms.FolderBrowserDialog()) {
                picker.Description = "选择要分析的文件夹（只读取文件信息）"; picker.ShowNewFolderButton = false;
                if (picker.ShowDialog() == System.Windows.Forms.DialogResult.OK) path.Text = picker.SelectedPath;
            }
        }
        public async void BeginScan() {
            if (busy) return;
            string target = path.Text.Trim().Trim('"');
            if (target.Length == 2 && target[1] == ':') target += "\\";
            if (string.IsNullOrWhiteSpace(target) || !Directory.Exists(Native.LongPath(System.IO.Path.GetFullPath(target)))) { MessageBox.Show(this, "请选择有效的磁盘或文件夹。", "磁盘透镜"); return; }
            SetBusy(true); cancellation = new CancellationTokenSource(); latestProgress = null; progressTimer.Start();
            status.Text = "正在扫描 " + target + (result == null ? "" : " · 图表暂时保留上次结果");
            try { var drive = new DriveInfo(System.IO.Path.GetPathRoot(target)); capacity.Text = Format.Bytes(drive.TotalSize); used.Text = Format.Bytes(drive.TotalSize - drive.AvailableFreeSpace); free.Text = Format.Bytes(drive.AvailableFreeSpace); } catch { }
            try {
                var scanner = new Scanner(); var token = cancellation.Token;
                var scannedResult = await Task.Run(() => scanner.Run(target, token, p => latestProgress = p));
                if (closing) return;
                ApplyResult(scannedResult);
                string snapshotPath = System.IO.Path.Combine(Data, "latest.dlens");
                try { await Task.Run(() => Snapshot.Save(scannedResult, snapshotPath)); }
                catch { status.Text += " · 自动快照保存失败，可手动保存。"; }
            } catch (Exception ex) { if (!closing) MessageBox.Show(this, "扫描未能完成：" + ex.Message, "磁盘透镜"); }
            finally { progressTimer.Stop(); SetBusy(false); if (cancellation != null) cancellation.Dispose(); cancellation = null; }
        }
        void SetBusy(bool value) { busy = value; scan.IsEnabled = !value; cancel.IsEnabled = value; drives.IsEnabled = !value; path.IsEnabled = !value; progress.IsIndeterminate = value; if (!value) progress.Value = 100; }
        void RenderProgress() {
            var p = latestProgress; if (p == null) return;
            scanned.Text = Format.Bytes(p.Allocated);
            status.Text = "扫描中  " + p.Files.ToString("N0") + " 个文件 · " + p.Directories.ToString("N0") + " 个目录 · " + TimeSpan.FromSeconds(p.Seconds).ToString(@"mm\:ss") + " · " + p.Current;
            status.ToolTip = p.Current;
        }
        public void ApplyResult(ScanResult value) {
            result = value; capacity.Text = Format.Bytes(value.Capacity); used.Text = Format.Bytes(value.Capacity - value.Free); free.Text = Format.Bytes(value.Free); scanned.Text = Format.Bytes(value.Root.Allocated);
            stamp.Text = "扫描于 " + value.ScannedAt.ToString("M/d HH:mm") + (value.Partial ? " · 已取消 / 部分结果" : " · 已完成") + " · 双击文件夹进入";
            errors.Content = "扫描说明 · " + value.ErrorCount.ToString("N0");
            note.Text = value.Deduplicated ? "共享硬链接只计一次，归属首次扫描路径；占用不等于可释放空间。小文件合并展示。" : "此范围未完整支持硬链接去重；占用仅作参考。小文件合并展示。";
            status.Text = (value.Partial ? "部分结果" : "扫描完成") + " · " + value.FileCount.ToString("N0") + " 个文件 · " + value.DirectoryCount.ToString("N0") + " 个目录 · " + value.Seconds.ToString("0.0") + " 秒 · " + value.ErrorCount + " 项未读 · " + value.Skipped.ToString("N0") + " 个链接已跳过";
            path.Text = value.Root.FullPath; Navigate(value.Root);
            WriteRuntime();
        }
        void Navigate(Node node) {
            if (node == null || !node.IsDirectory) return;
            current = node; selected = null; map.Root = node; map.Selected = null; map.Disk = Disk; map.InvalidateVisual();
            scopeTip.IsOpen = false; scope.Text = labels.Path(node); scopeTip.Content = scope.Text; scope.ToolTip = scopeTip; up.IsEnabled = node.Parent != null; rootButton.IsEnabled = result != null && node != result.Root;
            filter.Text = ""; RefreshTable(); UpdateSelection(node);
        }
        void GoUp() { if (current != null && current.Parent != null) Navigate(current.Parent); }
        void RefreshTable() {
            if (current == null || result == null) return;
            for (int i = 0; i < tabs.Length; i++) if (tabs[i] != null) tabs[i].Background = B(i == tab ? "#28545E" : "#1D2B38");
            string query = filter.Text.Trim(); rows = new List<Row>();
            if (tab == 2) {
                foreach (var pair in result.Types.OrderByDescending(x => x.Value[Disk ? 2 : 1])) {
                    if (query != "" && pair.Key.IndexOf(query, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    long bytes = pair.Value[Disk ? 2 : 1];
                    rows.Add(new Row { Name = labels.Value(pair.Key, "类型", pair.Key), Size = Format.Bytes(bytes), Logical = Format.Bytes(pair.Value[1]), Count = pair.Value[0].ToString(), Path = "整个扫描范围", Percent = result.Root.Size(Disk) == 0 ? "—" : (100.0 * bytes / result.Root.Size(Disk)).ToString("0.0") + "%" });
                }
            } else {
                IEnumerable<Node> values = tab == 0 ? current.Children() : result.LargeFiles;
                foreach (var node in values.OrderByDescending(x => x.Size(Disk))) {
                    if (query != "" && node.Name.IndexOf(query, StringComparison.OrdinalIgnoreCase) < 0 && node.FullPath.IndexOf(query, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    long denominator = tab == 0 ? current.Size(Disk) : result.Root.Size(Disk);
                    rows.Add(new Row { Node = node, Name = labels.Mode == LabelMode.Hidden ? "" : (node.IsDirectory ? "▸ " : node.IsGroup ? "≋ " : "") + labels.Name(node) + (node.Unreadable ? " [未读]" : ""), Size = Format.Bytes(node.Size(Disk)), Logical = Format.Bytes(node.Logical), Count = node.Files.ToString(), Path = labels.Path(node),
                        Percent = denominator == 0 ? "—" : (100.0 * node.Size(Disk) / denominator).ToString("0.0") + "%" });
                }
            }
            table.ItemsSource = rows;
            table.Columns[0].Header = tab == 2 ? "类型（整个扫描范围）" : tab == 1 ? "大文件（按文件大小选取）" : "当前层目录 / 文件";
            table.Columns[1].Header = Disk ? "占用" : "文件大小";
            table.Columns[3].Visibility = tab == 2 ? Visibility.Collapsed : Visibility.Visible;
        }
        void UpdateSelection(Node node) {
            selected = node; if (node == null) return;
            selection.Text = (node.IsDirectory ? "文件夹" : node.IsGroup ? "合并文件" : "文件") + "  ·  占用 " + Format.Bytes(node.Allocated) + "  /  文件大小 " + Format.Bytes(node.Logical) + "  ·  " + node.Files.ToString("N0") + " 个文件";
            detailPath.Text = labels.Path(node);
        }
        void OpenSelected() { OpenNode(selected ?? current); }
        async void OpenNode(Node node) {
            if (node == null || openingLocation) return;
            openingLocation = true; status.Text = "正在打开目录…";
            try {
                var target = await Task.Run(() => ExplorerLocation.Resolve(node));
                if (closing) return;
                bool fileSelected = ExplorerLocation.Open(target);
                status.Text = target.UsedAncestor ? "原目录已不存在或不可访问，已打开可访问的上级目录。" : target.FileMissing ? "文件已不存在或当前不可访问，已打开所在目录。" : fileSelected ? "已在资源管理器中打开目录并选中文件。" : target.File != null ? "已打开目录；文件当前无法选中。" : "已在资源管理器中打开目录。";
            } catch (Exception ex) { if (!closing) MessageBox.Show(this, "无法打开目录。请确认磁盘已连接、目录仍存在且有访问权限。\n" + (labels.Mode == LabelMode.Normal ? ex.Message : "可重新扫描更新目录信息。"), "磁盘透镜", MessageBoxButton.OK, MessageBoxImage.Information); }
            finally { openingLocation = false; }
        }
        void LocateNode(Node node) {
            if (node == null) return;
            Node directory = node.IsDirectory ? node : node.Parent; if (directory == null) return;
            tab = 0; Navigate(directory);
            map.Selected = node; UpdateSelection(node); map.InvalidateVisual();
            var row = rows.FirstOrDefault(x => x.Node != null && x.Node.FullPath == node.FullPath);
            if (row != null) { table.SelectedItem = row; table.ScrollIntoView(row); }
            status.Text = "已在图中定位所在目录；点击“打开目录”可进入资源管理器。";
        }
        void CopyPath() { CopyNodePath(selected ?? current); }
        void CopyNodePath(Node node) { if (node != null) Clipboard.SetText(node.IsGroup ? node.Parent.FullPath : node.FullPath); }
        void LoadDialog() { if (busy) return; var dialog = new OpenFileDialog { Filter = "磁盘透镜快照|*.dlens", InitialDirectory = Data }; if (dialog.ShowDialog(this) == true) LoadSnapshot(dialog.FileName); }
        public async void LoadSnapshot(string file) {
            if (busy) return; SetBusy(true); status.Text = "正在读取扫描快照…";
            try { var snapshot = await Task.Run(() => Snapshot.Load(file)); if (!closing) { ApplyResult(snapshot); stamp.Text += " · 历史快照，重新扫描可更新"; } }
            catch (Exception ex) { if (!closing) MessageBox.Show(this, "快照读取失败：" + ex.Message, "磁盘透镜"); }
            finally { SetBusy(false); }
        }
        async void SaveDialog() {
            if (result == null || busy) return;
            var dialog = new SaveFileDialog { Filter = "磁盘透镜快照|*.dlens", FileName = "磁盘扫描-" + result.ScannedAt.ToString("yyyyMMdd-HHmm") + ".dlens" };
            if (dialog.ShowDialog(this) == true) {
                SetBusy(true);
                try { var snapshot = result; await Task.Run(() => Snapshot.Save(snapshot, dialog.FileName)); status.Text = "扫描快照已保存：" + dialog.FileName; }
                catch (Exception ex) { if (!closing) MessageBox.Show(this, "快照保存失败：" + ex.Message, "磁盘透镜"); }
                finally { SetBusy(false); }
            }
        }
        static string Csv(string text) { if (text != null && text.Length > 0 && "=+-@".IndexOf(text[0]) >= 0) text = "'" + text; return "\"" + (text ?? "").Replace("\"", "\"\"") + "\""; }
        void ExportCsv() {
            if (result == null) return; var dialog = new SaveFileDialog { Filter = "CSV 列表|*.csv", FileName = "磁盘占用-" + DateTime.Now.ToString("yyyyMMdd-HHmm") + ".csv" };
            if (dialog.ShowDialog(this) != true) return;
            var lines = new List<string> { "名称,当前显示大小,文件大小,占比,文件数,路径,扫描时间,统计口径" };
            foreach (var row in rows) lines.Add(string.Join(",", new[] { row.Name, row.Size, row.Logical, row.Percent, row.Count, row.Path, result.ScannedAt.ToString("s"), Disk ? "占用空间（共享硬链接去重）" : "逻辑文件大小（含共享引用）" }.Select(Csv)));
            File.WriteAllLines(dialog.FileName, lines, new UTF8Encoding(true)); status.Text = "已导出当前列表：" + dialog.FileName;
        }
        void ShowErrors() {
            if (result == null) { ShowHelp(); return; }
            string summary = "扫描时间：" + result.ScannedAt + "\n状态：" + (result.Partial ? "部分结果（扫描已取消）" : "完成可访问范围") + "\n读取失败：" + result.ErrorCount + " 项（下方最多保留200项）\n跳过链接/占位文件：" + result.Skipped.ToString("N0") + " 项\n分配大小或文件编号未确定：" + result.AllocationUnknown + " 项\n硬链接去重：" + (result.Deduplicated ? "已启用（限本次扫描范围）" : "未完整支持") + "\n\n磁盘已使用与已扫描占用的差额包含未读保护目录、文件系统元数据、系统保留空间、其他数据流等，不代表垃圾。扫描期间文件可能变化。\n共享文件归属首次遇到的路径，移走某个目录不一定释放同样空间。\n\n" + (labels.Mode == LabelMode.Normal ? string.Join("\n", result.Errors) : "截图隐私模式下，错误明细中的路径已隐藏。");
            ShowText("扫描范围与说明", summary);
        }
        void ShowHelp() { ShowText("如何使用磁盘透镜", "1  选择磁盘或文件夹，点击开始扫描。扫描在后台进行，可取消并查看部分结果。\n\n2  矩形面积表示当前口径的占用；单击看详情，双击文件夹进入，点上一级或Backspace返回。图表最多显示3层。小文件合并展示，目录列表保留每层最大的8个文件，大文件页列出整个范围按文件大小选出的TOP 500。\n\n3  默认占用空间按NTFS文件编号去重；文件大小模式会包含共享引用。共享文件记在首次遇到的路径下，不能用目录面积推算删除可释放量。压缩和稀疏文件读取分配大小，目录本身元数据、其他数据流及受保护区域不在图中。\n\n4  保存/打开快照可回看，快照标有扫描日期。每次扫描会自动保存data/latest.dlens，启动默认打开上次结果。CSV导出当前列表。\n\n5  大文件页每行可直接打开目录并选中文件；右键方块或列表也可打开目录或在图中定位。Ctrl+Enter打开所选项目的目录。旧路径失效时尝试打开可访问的上级目录。所有打开操作只进入资源管理器。程序只分析文件信息，不删除、不迁移、不上传文件。Windows保护目录未读时会列在扫描说明中；需要更完整范围时可自行以管理员运行。\n\n快捷键：F5扫描当前输入路径；Backspace返回上级。磁盘已使用/可用来自扫描时的Windows卷信息。单位使用GiB（1024³字节）。"); }
        void ShowText(string title, string text) {
            var box = new TextBox { Text = text, IsReadOnly = true, TextWrapping = TextWrapping.Wrap, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Padding = new Thickness(20), Background = B("#15202A"), Foreground = B("#D2DFE8"), BorderThickness = new Thickness(0), FontSize = 13 };
            new Window { Owner = this, Title = title, Width = 780, Height = 590, MinWidth = 500, MinHeight = 300, WindowStartupLocation = WindowStartupLocation.CenterOwner, Content = box }.ShowDialog();
        }
        void WriteRuntime() {
            try { Directory.CreateDirectory(Data); File.WriteAllLines(System.IO.Path.Combine(Data, "runtime.txt"), new[] { "updatedAt=" + DateTime.Now.ToString("s"), "root=" + result.Root.FullPath, "scannedAt=" + result.ScannedAt.ToString("s"), "files=" + result.FileCount, "allocated=" + result.Root.Allocated, "logical=" + result.Root.Logical, "partial=" + result.Partial, "errors=" + result.ErrorCount, "deduplicated=" + result.Deduplicated, "processId=" + Process.GetCurrentProcess().Id }); } catch { }
        }
        public void Render(string file, int width, int height) {
            Width = width; Height = height; UpdateLayout();
            var content = (FrameworkElement)Content;
            int pixelWidth = (int)Math.Ceiling(content.ActualWidth + content.Margin.Left + content.Margin.Right);
            int pixelHeight = (int)Math.Ceiling(content.ActualHeight + content.Margin.Top + content.Margin.Bottom);
            var visual = new DrawingVisual();
            using (var context = visual.RenderOpen()) {
                context.DrawRectangle(Background, null, new Rect(0, 0, pixelWidth, pixelHeight));
                context.DrawRectangle(new VisualBrush(content) { Stretch = Stretch.Fill }, null,
                    new Rect(content.Margin.Left, content.Margin.Top, content.ActualWidth, content.ActualHeight));
            }
            var bitmap = new RenderTargetBitmap(pixelWidth, pixelHeight, 96, 96, PixelFormats.Pbgra32); bitmap.Render(visual);
            using (var stream = File.Create(file)) { var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap)); encoder.Save(stream); }
        }
    }
    public static class App {
        [STAThread] public static int Main(string[] args) {
            Directory.CreateDirectory(System.IO.Path.Combine(MainWindow.Home, "verification"));
            if (args.Length > 0 && args[0] == "--self-test") return Checks.Run();
            if (args.Length >= 3 && args[0] == "--scan") {
                try {
                    var result = new Scanner().Run(args[1], CancellationToken.None, p => { }); Snapshot.Save(result, args[2]);
                    File.WriteAllLines(args[2] + ".txt", new[] { "root=" + result.Root.FullPath, "files=" + result.FileCount, "directories=" + result.DirectoryCount, "allocated=" + result.Root.Allocated, "logical=" + result.Root.Logical, "seconds=" + result.Seconds, "errors=" + result.ErrorCount, "skipped=" + result.Skipped, "deduplicated=" + result.Deduplicated }); return 0;
                } catch (Exception ex) { File.WriteAllText(System.IO.Path.Combine(MainWindow.Home, "verification", "scan-error.txt"), ex.ToString()); return 1; }
            }
            var application = new Application();
            application.DispatcherUnhandledException += delegate(object sender, DispatcherUnhandledExceptionEventArgs e) { MessageBox.Show(e.Exception.Message, "磁盘透镜"); e.Handled = true; };
            var window = new MainWindow();
            window.Loaded += delegate {
                if (args.Length >= 3 && args[0] == "--preview") {
                    try {
                        window.ApplyResult(Snapshot.Load(args[1]));
                        if (args.Length > 5) window.SetLabelMode((LabelMode)int.Parse(args[5]));
                        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(600) }; timer.Tick += delegate { timer.Stop(); window.Render(args[2], args.Length > 3 ? int.Parse(args[3]) : 1400, args.Length > 4 ? int.Parse(args[4]) : 900); application.Shutdown(); }; timer.Start();
                    } catch (Exception ex) { File.WriteAllText(args[2] + ".error.txt", ex.ToString()); application.Shutdown(1); }
                } else {
                    string file = args.Length >= 2 && args[0] == "--open" ? args[1] : System.IO.Path.Combine(MainWindow.Data, "latest.dlens");
                    if (File.Exists(file)) window.LoadSnapshot(file);
                }
            };
            return application.Run(window);
        }
    }
}
