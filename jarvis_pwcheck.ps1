# Проверка пароля на утечки (Have I Been Pwned, метод k-anonymity).
# Пароль НИКУДА не отправляется и не сохраняется: на компьютере считается SHA-1,
# в интернет уходят только первые 5 символов хеша, совпадение ищется локально.
param([string]$SelfTest)   # только для проверки: -SelfTest <пароль> печатает число утечек без окна

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Get-PwnedCount([string]$plain) {
    $sha = [Security.Cryptography.SHA1]::Create()
    $hash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($plain)) | ForEach-Object { $_.ToString('X2') })
    $prefix = $hash.Substring(0, 5); $suffix = $hash.Substring(5)
    $req = [Net.HttpWebRequest]::Create("https://api.pwnedpasswords.com/range/$prefix")
    $req.UserAgent = 'Jarvis-PwCheck'; $req.Headers.Add('Add-Padding', 'true'); $req.Timeout = 15000
    $resp = $req.GetResponse(); $body = (New-Object IO.StreamReader $resp.GetResponseStream()).ReadToEnd(); $resp.Close()
    foreach ($line in $body -split "`r?`n") {
        $parts = $line.Split(':')
        if ($parts.Count -eq 2 -and $parts[0] -eq $suffix) { return [int64]$parts[1] }   # padding-строки имеют счётчик 0
    }
    return 0
}

function Get-Strength([string]$p) {
    $classes = 0
    foreach ($rx in '[a-zа-яё]', '[A-ZА-ЯЁ]', '\d', '[^a-zA-Zа-яА-ЯёЁ\d]') { if ($p -cmatch $rx) { $classes++ } }
    $score = 0
    if ($p.Length -ge 8) { $score++ }; if ($p.Length -ge 12) { $score++ }; if ($p.Length -ge 16) { $score++ }
    $score += [Math]::Max(0, $classes - 1)
    if ($p -match '(.)\1\1') { $score-- }
    if ($p -match '^(?:\d+|[a-zA-Z]+)$') { $score-- }
    [Math]::Max(0, [Math]::Min(5, $score))
}

if ($SelfTest) { Get-PwnedCount $SelfTest; return }

# ---------- окно ----------
Add-Type -Namespace JDpi2 -Name Api -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(System.IntPtr v);'
[void][JDpi2.Api]::SetProcessDpiAwarenessContext([IntPtr](-4))
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Джарвис — проверка пароля" SizeToContent="WidthAndHeight" WindowStartupLocation="CenterScreen"
        WindowStyle="None" AllowsTransparency="True" Background="Transparent" Topmost="True" ResizeMode="NoResize"
        UseLayoutRounding="True" TextOptions.TextFormattingMode="Ideal">
  <Border CornerRadius="20" Margin="28" Padding="26,22,26,22" BorderThickness="1" BorderBrush="#24FFFFFF">
    <Border.Background>
      <LinearGradientBrush StartPoint="0,0" EndPoint="0.3,1">
        <GradientStop Color="#FA111827" Offset="0"/><GradientStop Color="#FA0A0E15" Offset="1"/>
      </LinearGradientBrush>
    </Border.Background>
    <Border.Effect><DropShadowEffect BlurRadius="36" ShadowDepth="6" Opacity="0.6" Color="#000000"/></Border.Effect>
    <StackPanel Width="440">
      <Grid Margin="0,0,0,14">
        <StackPanel Orientation="Horizontal">
          <TextBlock Text="🛡" FontSize="18" Margin="0,0,10,0" VerticalAlignment="Center"/>
          <TextBlock Text="Проверка пароля на утечки" Foreground="#F1F5F9" FontSize="17" FontWeight="SemiBold" FontFamily="Segoe UI Variable Display" VerticalAlignment="Center"/>
        </StackPanel>
        <Button x:Name="CloseBtn" Content="✕" Width="28" Height="28" HorizontalAlignment="Right" Cursor="Hand"
                Foreground="#94A3B8" Background="#0AFFFFFF" BorderBrush="#14FFFFFF" BorderThickness="1" FontSize="11"/>
      </Grid>
      <TextBlock TextWrapping="Wrap" Foreground="#94A3B8" FontSize="12.5" FontFamily="Segoe UI Variable Text" Margin="0,0,0,14"
                 Text="Пароль не покидает компьютер: в базу Have I Been Pwned уходят только первые 5 символов его SHA-1 хеша, сравнение — здесь. Ничего не сохраняется."/>
      <Border CornerRadius="12" Background="#0DFFFFFF" BorderBrush="#2438BDF8" BorderThickness="1" Padding="12,2,12,2">
        <PasswordBox x:Name="Pw" Background="Transparent" BorderThickness="0" Foreground="#F8FAFC" FontSize="16"
                     CaretBrush="#38BDF8" Padding="0,9,0,9" FontFamily="Cascadia Mono"/>
      </Border>
      <Grid Margin="0,12,0,0">
        <TextBlock Text="Enter — проверить · Esc — закрыть" Foreground="#475569" FontSize="11.5" FontFamily="Segoe UI Variable Text" VerticalAlignment="Center"/>
        <Button x:Name="CheckBtn" Content="Проверить" HorizontalAlignment="Right" Padding="18,8" Cursor="Hand" FontSize="13.5"
                Foreground="#E0F2FE" Background="#2638BDF8" BorderBrush="#7338BDF8" BorderThickness="1" FontFamily="Segoe UI Variable Text"/>
      </Grid>
      <Border x:Name="ResultBox" Margin="0,16,0,0" CornerRadius="12" Padding="16,12" Visibility="Collapsed" BorderThickness="1">
        <StackPanel>
          <TextBlock x:Name="ResultTitle" FontSize="15" FontWeight="SemiBold" FontFamily="Segoe UI Variable Display" TextWrapping="Wrap"/>
          <TextBlock x:Name="ResultText" FontSize="12.5" Foreground="#CBD5E1" FontFamily="Segoe UI Variable Text" TextWrapping="Wrap" Margin="0,6,0,0"/>
          <Grid Margin="0,10,0,0">
            <TextBlock Text="Надёжность" Foreground="#64748B" FontSize="11.5" FontFamily="Segoe UI Variable Text"/>
            <StackPanel x:Name="StrengthBars" Orientation="Horizontal" HorizontalAlignment="Right"/>
          </Grid>
        </StackPanel>
      </Border>
    </StackPanel>
  </Border>
</Window>
'@
$win = [Windows.Markup.XamlReader]::Parse($xaml)
$BC = New-Object Windows.Media.BrushConverter
$pw = $win.FindName('Pw'); $box = $win.FindName('ResultBox')
$win.Add_MouseLeftButtonDown({ $win.DragMove() })
$win.FindName('CloseBtn').Add_Click({ $win.Close() })
$win.Add_ContentRendered({ $pw.Focus() | Out-Null })

function Show-Result([string]$title, [string]$text, [string]$color, [int]$strength) {
    $box.Visibility = 'Visible'
    $c = [Windows.Media.ColorConverter]::ConvertFromString($color); $bg = $c; $bg.A = 28; $bd = $c; $bd.A = 110
    $box.Background = New-Object Windows.Media.SolidColorBrush $bg; $box.BorderBrush = New-Object Windows.Media.SolidColorBrush $bd
    $win.FindName('ResultTitle').Text = $title; $win.FindName('ResultTitle').Foreground = $BC.ConvertFromString($color)
    $win.FindName('ResultText').Text = $text
    $bars = $win.FindName('StrengthBars'); $bars.Children.Clear()
    $sc = if ($strength -le 1) { '#F43F5E' } elseif ($strength -le 3) { '#FBBF24' } else { '#34D399' }
    for ($i = 0; $i -lt 5; $i++) {
        $r = New-Object Windows.Shapes.Rectangle; $r.Width = 22; $r.Height = 5; $r.RadiusX = 2.5; $r.RadiusY = 2.5; $r.Margin = '3,0,0,0'
        $r.Fill = $BC.ConvertFromString($(if ($i -lt $strength) { $sc } else { '#1AFFFFFF' })); [void]$bars.Children.Add($r)
    }
}

$doCheck = {
    $plain = $pw.Password
    if (-not $plain) { return }
    $win.FindName('CheckBtn').IsEnabled = $false; $win.FindName('CheckBtn').Content = 'Проверяю…'
    $win.Dispatcher.Invoke([Action]{}, 'Render')
    try {
        $n = Get-PwnedCount $plain
        $st = Get-Strength $plain
        if ($n -gt 0) {
            Show-Result ("⚠ Найден в утечках: {0:N0} раз" -f $n) "Этот пароль уже есть в базах взломанных паролей — злоумышленники подбирают такие первыми. Смените его везде, где он используется, и включите двухфакторную защиту." '#F43F5E' ([Math]::Min($st, 1))
        } elseif ($st -le 2) {
            Show-Result '✓ В утечках не найден' 'Но пароль слабый: используйте 12+ символов, буквы разного регистра, цифры и знаки. Лучше — фраза из 4–5 случайных слов или менеджер паролей.' '#FBBF24' $st
        } else {
            Show-Result '✓ В утечках не найден' 'Пароль не встречается в известных утечках и выглядит надёжным. Главное — не используйте его на нескольких сайтах.' '#34D399' $st
        }
    } catch {
        Show-Result 'Не удалось проверить' 'Нет связи с сервисом Have I Been Pwned. Проверьте интернет и попробуйте ещё раз.' '#94A3B8' 0
    } finally {
        $plain = $null; $pw.Clear()                      # пароль не держим в памяти и в поле
        $win.FindName('CheckBtn').IsEnabled = $true; $win.FindName('CheckBtn').Content = 'Проверить'
        $pw.Focus() | Out-Null
    }
}
$win.FindName('CheckBtn').Add_Click($doCheck)
$win.Add_KeyDown({ param($s, $e) if ($e.Key -eq 'Escape') { $win.Close() } elseif ($e.Key -eq 'Return') { & $doCheck } })
if ($env:JARVIS_SNAPSHOT) {
    $win.Add_ContentRendered({
        Show-Result ("⚠ Найден в утечках: {0:N0} раз" -f 52373976) "Этот пароль уже есть в базах взломанных паролей — злоумышленники подбирают такие первыми. Смените его везде, где он используется, и включите двухфакторную защиту." '#F43F5E' 0
        $st = New-Object Windows.Threading.DispatcherTimer; $st.Interval = [TimeSpan]::FromSeconds(1)
        $st.Add_Tick({ $this.Stop(); $el = $win.Content
            $rtb = New-Object Windows.Media.Imaging.RenderTargetBitmap ([int]$win.ActualWidth), ([int]$win.ActualHeight), 96, 96, ([Windows.Media.PixelFormats]::Pbgra32)
            $rtb.Render($el); $enc = New-Object Windows.Media.Imaging.PngBitmapEncoder; $enc.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($rtb))
            $fs = [IO.File]::Create($env:JARVIS_SNAPSHOT); $enc.Save($fs); $fs.Close(); $win.Close() })
        $st.Start()
    })
}
[void]$win.ShowDialog()
