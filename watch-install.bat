@echo off
rem Puts TuneLink on a Wear OS watch over Wi-Fi, with a window that says what to do. Needed once: later the app on
rem the watch updates itself. It gets Google's adb and the newest watch app from GitHub, or takes a
rem TuneLink-watch-*.apk beside this file.
set "TUNELINK_SELF=%~f0"
start "" powershell -NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:TUNELINK_SELF); & ([ScriptBlock]::Create($t.Substring($t.LastIndexOf('#' + 'BEGIN'))))"
exit /b

#BEGIN
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase

# What the window and the worker behind it tell each other.
$s = [Hashtable]::Synchronized(@{
    Stage = 'prepare'; Text = 'Getting ready...'; Part = -1; Problem = ''; Go = $false; Address = ''; Code = ''
    Self = $env:TUNELINK_SELF; Adb = $env:TUNELINK_ADB; Work = (Join-Path $env:TEMP 'TuneLink-watch')
})

$work = {
    param($s)
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    function Adb([string]$line, [int]$seconds = 60) {
        $start = New-Object Diagnostics.ProcessStartInfo $s.Adb, $line
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $run = [Diagnostics.Process]::Start($start)
        $out = $run.StandardOutput.ReadToEndAsync()
        $err = $run.StandardError.ReadToEndAsync()
        if (-not $run.WaitForExit($seconds * 1000)) {
            try { $run.Kill() } catch { }
            return 'The watch did not answer.'
        }
        [void][Threading.Tasks.Task]::WaitAll(@($out, $err), 3000)
        $said = ''
        foreach ($part in $out, $err) { if ($part.IsCompleted) { $said += $part.Result } }
        $said.Trim()
    }

    # The phone may be connected to this PC too, and the watch can show up twice, so look for watches.
    function Find-Watch {
        foreach ($line in (Adb 'devices') -split "`n") {
            if ($line -match '^(\S.*?)\s+device\s*$') {
                $serial = $Matches[1]
                if ((Adb "-s `"$serial`" shell getprop ro.build.characteristics" 15) -match 'watch') { return $serial }
            }
        }
    }

    function Get-File($address, $file) {
        $request = [Net.WebRequest]::Create($address)
        $request.UserAgent = 'TuneLink'
        $request.Timeout = 30000
        $request.ReadWriteTimeout = 30000
        $answer = $request.GetResponse()
        try {
            $from = $answer.GetResponseStream()
            $to = [IO.File]::Create($file)
            try {
                $piece = New-Object byte[] 262144
                $done = 0
                while (($n = $from.Read($piece, 0, $piece.Length)) -gt 0) {
                    $to.Write($piece, 0, $n)
                    $done += $n
                    if ($answer.ContentLength -gt 0) { $s.Part = $done / $answer.ContentLength }
                }
            } finally { $to.Close() }
        } finally { $answer.Close(); $s.Part = -1 }
    }

    function Wait-Go($stage, $text) {
        $s.Text = $text
        $s.Go = $false
        $s.Stage = $stage
        while (-not $s.Go) { Start-Sleep -Milliseconds 100 }
        $s.Problem = ''
        $s.Stage = 'busy'
    }

    try {
        New-Item -ItemType Directory -Force $s.Work | Out-Null
        if (-not $s.Adb) {
            $s.Adb = Join-Path $s.Work 'platform-tools\adb.exe'
            if (-not (Test-Path $s.Adb)) {
                $s.Text = "Getting Google's install tool..."
                $zip = Join-Path $s.Work 'platform-tools.zip'
                Get-File 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' $zip
                $s.Text = 'Unpacking the install tool...'
                Expand-Archive $zip $s.Work -Force
                Remove-Item $zip
            }
        }
        $beside = Get-ChildItem (Split-Path $s.Self) -Filter 'TuneLink-watch-*.apk' | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($beside) {
            $apk = $beside.FullName
        } else {
            $s.Text = 'Getting the newest TuneLink for the watch...'
            $releases = Invoke-RestMethod -UseBasicParsing 'https://api.github.com/repos/SoggyBrisket/YT-DLP-TuneLink/releases?per_page=30' -Headers @{ 'User-Agent' = 'TuneLink' }
            $file = $releases | Where-Object { -not $_.draft -and -not $_.prerelease } | ForEach-Object { $_.assets } |
                Where-Object { $_.name -match '^TuneLink-watch-[0-9]+(\.[0-9]+){1,3}\.apk$' } |
                Sort-Object { [version]($_.name -replace '^TuneLink-watch-|\.apk$') } | Select-Object -Last 1
            if (-not $file) { throw 'There is no watch app on GitHub yet.' }
            $apk = Join-Path $s.Work $file.name
            Get-File $file.browser_download_url $apk
            if ($file.digest -and $file.digest -ne ('sha256:' + (Get-FileHash $apk -Algorithm SHA256).Hash.ToLower())) {
                Remove-Item $apk
                throw 'The download is damaged. Please try again.'
            }
        }

        $s.Text = 'Looking for a watch...'
        [void](Adb 'start-server')
        $watch = Find-Watch
        while (-not $watch) {
            Wait-Go 'pair' 'Ready. Follow the steps on your watch.'
            $s.Text = 'Pairing with the watch...'
            $said = Adb "pair $($s.Address) $($s.Code)" 40
            if ($said -notmatch 'Successfully paired') {
                $s.Problem = "The watch didn't accept that. Press Pair new device on it again: it shows a new code and port each time. Check that the watch and this PC are on the same Wi-Fi.`n($said)"
                continue
            }
            $s.Text = 'Paired. Looking for the watch...'
            for ($i = 0; $i -lt 8 -and -not $watch; $i++) { Start-Sleep 1; $watch = Find-Watch }
            while (-not $watch) {
                Wait-Go 'connect' 'Paired. One more number.'
                $s.Text = 'Connecting to the watch...'
                $said = Adb "connect $($s.Address)" 30
                $watch = Find-Watch
                if (-not $watch) { $s.Problem = "That didn't work. Look at the port on the Wireless debugging page again.`n($said)" }
            }
        }

        $s.Stage = 'busy'
        $s.Text = 'Installing TuneLink on the watch. This takes a minute...'
        $said = Adb "-s `"$watch`" install -r `"$apk`"" 300
        if ($said -notmatch 'Success') {
            if ($said -match 'UPDATE_INCOMPATIBLE') { throw 'Another TuneLink is on the watch. Uninstall it there first, then open this again.' }
            throw "The watch refused it: $said"
        }
        [void](Adb "-s `"$watch`" shell am start -n app.tunelink/tunelink.watch.android.WatchActivity" 20)
        $s.Text = 'TuneLink is on your watch.'
        $s.Stage = 'done'
    } catch {
        $s.Problem = $_.Exception.Message
        $s.Text = 'This stopped.'
        $s.Stage = 'failed'
    }
}

[xml]$page = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
    Title="TuneLink for your watch" Width="900" Height="620" ResizeMode="CanMinimize" WindowStartupLocation="CenterScreen"
    Background="#12141C" Foreground="#F3F4F8" FontFamily="Segoe UI" FontSize="15" UseLayoutRounding="True">
  <Window.Resources>
    <Style TargetType="TextBox">
      <Setter Property="Background" Value="#262A38"/><Setter Property="Foreground" Value="#F3F4F8"/>
      <Setter Property="CaretBrush" Value="#F3F4F8"/><Setter Property="BorderBrush" Value="#59617C"/>
      <Setter Property="Padding" Value="8,6"/><Setter Property="FontSize" Value="17"/>
    </Style>
    <Style TargetType="Button">
      <Setter Property="Background" Value="#8EA2FF"/><Setter Property="Foreground" Value="#0B0D13"/>
      <Setter Property="FontWeight" Value="SemiBold"/><Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template"><Setter.Value>
        <ControlTemplate TargetType="Button">
          <Border x:Name="b" Background="{TemplateBinding Background}" CornerRadius="19" Padding="24,8" BorderThickness="2" BorderBrush="Transparent">
            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
          </Border>
          <ControlTemplate.Triggers>
            <Trigger Property="IsEnabled" Value="False"><Setter TargetName="b" Property="Opacity" Value="0.4"/></Trigger>
            <Trigger Property="IsMouseOver" Value="True"><Setter TargetName="b" Property="Opacity" Value="0.88"/></Trigger>
            <Trigger Property="IsKeyboardFocused" Value="True"><Setter TargetName="b" Property="BorderBrush" Value="#F3F4F8"/></Trigger>
          </ControlTemplate.Triggers>
        </ControlTemplate>
      </Setter.Value></Setter>
    </Style>
  </Window.Resources>
  <Grid ClipToBounds="True">
    <!-- The watch app's controls, large and dim behind the text. -->
    <Viewbox Width="570" Height="570" HorizontalAlignment="Right" Margin="0,0,-92,0" Opacity="0.7" IsHitTestVisible="False">
      <Canvas Width="228" Height="228">
        <Ellipse Width="228" Height="228">
          <Ellipse.Fill><LinearGradientBrush StartPoint="0,0" EndPoint="0,1">
            <GradientStop Color="#7A4A2A" Offset="0"/><GradientStop Color="#4A2A44" Offset="0.5"/><GradientStop Color="#140E24" Offset="0.8"/>
          </LinearGradientBrush></Ellipse.Fill>
        </Ellipse>
        <Path Stroke="#4A5170" StrokeThickness="4" StrokeStartLineCap="Round" StrokeEndLineCap="Round" Data="M 45.9 195.2 A 106 106 0 1 1 182.1 195.2"/>
        <Path Stroke="#8EA2FF" StrokeThickness="4" StrokeStartLineCap="Round" StrokeEndLineCap="Round" Data="M 45.9 195.2 A 106 106 0 0 1 20.2 64.5"/>
        <TextBlock Canvas.Left="36" Canvas.Top="30" Width="156" TextAlignment="Center" FontSize="16" FontWeight="SemiBold" Text="Paper Lanterns"/>
        <TextBlock Canvas.Left="36" Canvas.Top="51" Width="156" TextAlignment="Center" FontSize="13" Text="Mira Vale"/>
        <Ellipse Canvas.Left="83" Canvas.Top="75" Width="62" Height="62" Fill="#8EA2FF"/>
        <Path Canvas.Left="99" Canvas.Top="91" Fill="#0B0D13" Data="M6 4h4.2v16H6zM13.8 4H18v16h-4.2z"><Path.RenderTransform><ScaleTransform ScaleX="1.25" ScaleY="1.25"/></Path.RenderTransform></Path>
        <Path Canvas.Left="33" Canvas.Top="93" Fill="#F3F4F8" Data="M19 5.2c0-.8-.9-1.2-1.5-.8L9 11V5H6v14h3v-6l8.5 6.6c.6.4 1.5 0 1.5-.8z"><Path.RenderTransform><ScaleTransform ScaleX="1.08" ScaleY="1.08"/></Path.RenderTransform></Path>
        <Path Canvas.Left="169" Canvas.Top="93" Fill="#F3F4F8" Data="M5 5.2c0-.8.9-1.2 1.5-.8L15 11V5h3v14h-3v-6l-8.5 6.6c-.6.4-1.5 0-1.5-.8z"><Path.RenderTransform><ScaleTransform ScaleX="1.08" ScaleY="1.08"/></Path.RenderTransform></Path>
        <Ellipse Canvas.Left="36" Canvas.Top="142" Width="48" Height="48" Fill="#262A38"/>
        <Ellipse Canvas.Left="144" Canvas.Top="142" Width="48" Height="48" Fill="#262A38"/>
        <Path Canvas.Left="72" Canvas.Top="178" Stroke="#F3F4F8" StrokeThickness="1.7" StrokeLineJoin="Round" Data="M7 11v9H4.5A1.5 1.5 0 0 1 3 18.5v-6A1.5 1.5 0 0 1 4.5 11zM7 11l3.6-7.4c1.5 0 2.7 1.2 2.7 2.7V9.5h5.1c1.3 0 2.3 1.2 2.1 2.5l-1 6c-.2 1.2-1.2 2-2.3 2H7"><Path.RenderTransform><RotateTransform Angle="180"/></Path.RenderTransform></Path>
        <Path Canvas.Left="156" Canvas.Top="154" Stroke="#F3F4F8" StrokeThickness="1.7" StrokeLineJoin="Round" Data="M7 11v9H4.5A1.5 1.5 0 0 1 3 18.5v-6A1.5 1.5 0 0 1 4.5 11zM7 11l3.6-7.4c1.5 0 2.7 1.2 2.7 2.7V9.5h5.1c1.3 0 2.3 1.2 2.1 2.5l-1 6c-.2 1.2-1.2 2-2.3 2H7"/>
        <TextBlock Canvas.Left="84" Canvas.Top="153" Width="60" TextAlignment="Center" FontSize="18" FontWeight="Bold" Foreground="#8EA2FF" Text="+80"/>
        <Ellipse Canvas.Left="101" Canvas.Top="212" Width="5" Height="5" Fill="#F3F4F8"/>
        <Ellipse Canvas.Left="111" Canvas.Top="212" Width="5" Height="5" Fill="#7A8096"/>
        <Ellipse Canvas.Left="121" Canvas.Top="212" Width="5" Height="5" Fill="#7A8096"/>
      </Canvas>
    </Viewbox>
    <Rectangle><Rectangle.Fill><LinearGradientBrush StartPoint="0,0" EndPoint="1,0">
      <GradientStop Color="#FF12141C" Offset="0.3"/><GradientStop Color="#DC12141C" Offset="0.56"/><GradientStop Color="#0012141C" Offset="0.95"/>
    </LinearGradientBrush></Rectangle.Fill></Rectangle>

    <Grid Width="500" HorizontalAlignment="Left" Margin="36,26,0,24">
      <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="*"/><RowDefinition Height="Auto"/></Grid.RowDefinitions>
      <StackPanel>
        <TextBlock FontSize="27" FontWeight="Bold" Text="Put TuneLink on your watch"/>
        <TextBlock Foreground="#B9BED0" Margin="0,4,0,0" TextWrapping="Wrap" Text="You need this once. Later versions install from the watch itself."/>
      </StackPanel>
      <StackPanel Grid.Row="1" VerticalAlignment="Center">
        <StackPanel x:Name="Steps">
          <TextBlock TextWrapping="Wrap" Margin="0,0,0,12"><Run Foreground="#8EA2FF" FontWeight="Bold">1&#160;&#160;&#160;</Run>Connect the watch to the same Wi-Fi as this PC.</TextBlock>
          <TextBlock TextWrapping="Wrap" Margin="0,0,0,12"><Run Foreground="#8EA2FF" FontWeight="Bold">2&#160;&#160;&#160;</Run>On the watch, open <Bold>Settings &gt; System &gt; About &gt; Versions</Bold> and press <Bold>Build number</Bold> seven times.</TextBlock>
          <TextBlock TextWrapping="Wrap" Margin="0,0,0,12"><Run Foreground="#8EA2FF" FontWeight="Bold">3&#160;&#160;&#160;</Run>Go to <Bold>Settings &gt; Developer options</Bold> and turn on <Bold>ADB debugging</Bold> and <Bold>Wireless debugging</Bold>.</TextBlock>
          <TextBlock TextWrapping="Wrap" Margin="0,0,0,12"><Run Foreground="#8EA2FF" FontWeight="Bold">4&#160;&#160;&#160;</Run>Open <Bold>Wireless debugging</Bold>, press <Bold>Pair new device</Bold> and leave that page open.</TextBlock>
          <TextBlock TextWrapping="Wrap" Margin="0,0,0,8"><Run Foreground="#8EA2FF" FontWeight="Bold">5&#160;&#160;&#160;</Run>Type in what the watch shows:</TextBlock>
        </StackPanel>
        <TextBlock x:Name="Second" TextWrapping="Wrap" Margin="0,0,0,12" Visibility="Collapsed">On the watch, go back one page, to <Bold>Wireless debugging</Bold>. It shows the address with <Bold>another port</Bold>. Type that in:</TextBlock>
        <TextBlock x:Name="Finished" TextWrapping="Wrap" Visibility="Collapsed" LineHeight="24"><Run FontSize="19" FontWeight="SemiBold">TuneLink is on your watch.</Run><LineBreak/><LineBreak/><Run Foreground="#8EA2FF" FontWeight="Bold">1&#160;&#160;&#160;</Run>Open TuneLink on the phone and install the update if it offers one. Both need the same version.<LineBreak/><Run Foreground="#8EA2FF" FontWeight="Bold">2&#160;&#160;&#160;</Run>Open TuneLink on the watch. It finds the phone by itself.<LineBreak/><Run Foreground="#8EA2FF" FontWeight="Bold">3&#160;&#160;&#160;</Run>Turn <Bold>Wireless debugging</Bold> off again on the watch.</TextBlock>
        <StackPanel x:Name="Form" Orientation="Horizontal">
          <StackPanel Width="212" Margin="0,0,12,0">
            <TextBlock FontSize="13" Foreground="#B9BED0" Margin="0,0,0,4" Text="Address and port"/>
            <TextBox x:Name="Address" AutomationProperties.Name="Address and port" MaxLength="40"/>
            <TextBlock FontSize="12" Foreground="#B9BED0" Margin="0,4,0,0" Text="Like 192.168.1.23:41234"/>
          </StackPanel>
          <StackPanel x:Name="CodePart" Width="116" Margin="0,0,16,0">
            <TextBlock FontSize="13" Foreground="#B9BED0" Margin="0,0,0,4" Text="Pairing code"/>
            <TextBox x:Name="Code" AutomationProperties.Name="Pairing code" MaxLength="12"/>
            <TextBlock FontSize="12" Foreground="#B9BED0" Margin="0,4,0,0" Text="6 digits"/>
          </StackPanel>
          <Button x:Name="Go" Content="Install" IsDefault="True" IsEnabled="False" Height="39" VerticalAlignment="Center"/>
        </StackPanel>
      </StackPanel>
      <StackPanel Grid.Row="2">
        <TextBlock x:Name="Problem" TextWrapping="Wrap" Foreground="#FFB38A" MaxHeight="110" TextTrimming="CharacterEllipsis" Margin="0,0,0,8" Visibility="Collapsed"/>
        <TextBlock x:Name="Status" TextWrapping="Wrap" Margin="0,0,0,8"/>
        <ProgressBar x:Name="Bar" Height="5" Maximum="1" Background="#262A38" Foreground="#8EA2FF" BorderThickness="0"/>
      </StackPanel>
    </Grid>
  </Grid>
</Window>
'@

try {
    $window = [Windows.Markup.XamlReader]::Load((New-Object Xml.XmlNodeReader $page))
    $ui = @{}
    foreach ($name in 'Steps', 'Second', 'Finished', 'Form', 'CodePart', 'Address', 'Code', 'Go', 'Problem', 'Status', 'Bar') { $ui[$name] = $window.FindName($name) }

    function Clean($box) { $box.Text -replace '\s', '' }
    function Show($part, $isShown) { $part.Visibility = if ($isShown) { 'Visible' } else { 'Collapsed' } }
    $script:shown = ''

    $look = {
        $stage = $s.Stage
        $ui.Status.Text = $s.Text
        $ui.Problem.Text = $s.Problem
        Show $ui.Problem ($s.Problem -ne '')
        $isWaiting = $stage -eq 'pair' -or $stage -eq 'connect'
        Show $ui.Bar ($stage -eq 'prepare' -or $stage -eq 'busy')
        $ui.Bar.IsIndeterminate = $s.Part -lt 0
        if ($s.Part -ge 0) { $ui.Bar.Value = $s.Part }
        if ($stage -ne $script:shown) {
            $script:shown = $stage
            if ($stage -eq 'connect') {
                Show $ui.Steps $false; Show $ui.CodePart $false; Show $ui.Second $true
                $ui.Address.Text = ($s.Address -replace ':.*', ':')
                $ui.Address.CaretIndex = $ui.Address.Text.Length
                [void]$ui.Address.Focus()
            }
            if ($stage -eq 'done') { Show $ui.Steps $false; Show $ui.Second $false; Show $ui.Form $false; Show $ui.Finished $true }
            if ($stage -eq 'failed') { Show $ui.Form $false }
        }
        $isRight = (Clean $ui.Address) -match '^\d{1,3}(\.\d{1,3}){3}:\d{1,5}$'
        if ($ui.CodePart.Visibility -eq 'Visible') { $isRight = $isRight -and (Clean $ui.Code) -match '^\d{6}$' }
        $ui.Go.IsEnabled = $isWaiting -and $isRight
    }
    $ui.Go.Add_Click({
        $s.Address = Clean $ui.Address
        $s.Code = Clean $ui.Code
        $s.Stage = 'busy'
        $s.Go = $true
        & $look
    })
    $clock = New-Object Windows.Threading.DispatcherTimer
    $clock.Interval = [TimeSpan]::FromMilliseconds(150)
    $clock.Add_Tick($look)
    $clock.Start()

    $shell = [PowerShell]::Create()
    [void]$shell.AddScript($work.ToString()).AddArgument($s)
    [void]$shell.BeginInvoke()
    [void]$ui.Address.Focus()
    [void]$window.ShowDialog()
    $clock.Stop()
    # Only the adb that this window got. One that was here before may be in use.
    if ($s.Adb -and -not $env:TUNELINK_ADB -and (Test-Path $s.Adb)) { Start-Process $s.Adb 'kill-server' -WindowStyle Hidden }
} catch {
    [void][Windows.MessageBox]::Show("This window can't be shown: $($_.Exception.Message)", 'TuneLink for your watch')
}
[Environment]::Exit(0)
