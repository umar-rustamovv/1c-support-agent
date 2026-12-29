# Прочитать текст с картинок встроенным в Windows распознаванием: бесплатно, без интернета.
# Пути приходят по одному в строке, ответ: строка JSON на картинку {"file","text"}
param([string]$Language = "en-US")
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Console]::InputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$task = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Result($operation, [type]$type) { $t = $task.MakeGenericMethod($type).Invoke($null, @($operation)); [void]$t.Wait(20000); $t.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]::new($Language))
if ($null -eq $engine) { throw "нет распознавания для $Language" }
while ($null -ne ($path = [Console]::In.ReadLine())) {
    if (-not $path) { continue }
    $text = ""
    try {
        $file = Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Wait-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $scale = [Math]::Min(2.0, 3800.0 / [Math]::Max($decoder.PixelWidth, $decoder.PixelHeight))
        $change = [Windows.Graphics.Imaging.BitmapTransform, Windows.Graphics, ContentType = WindowsRuntime]::new()
        $change.ScaledWidth = [uint32]($decoder.PixelWidth * $scale); $change.ScaledHeight = [uint32]($decoder.PixelHeight * $scale); $change.InterpolationMode = "Cubic"
        $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync("Bgra8", "Premultiplied", $change, "RespectExifOrientation", "DoNotColorManage")) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $text = ((Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])).Lines | ForEach-Object { $_.Text }) -join "`n"
        $stream.Dispose()
    } catch { $text = "" }
    [Console]::Out.WriteLine((@{ file = $path; text = $text } | ConvertTo-Json -Compress)); [Console]::Out.Flush()
}
