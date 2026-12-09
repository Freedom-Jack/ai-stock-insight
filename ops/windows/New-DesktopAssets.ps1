param([Parameter(Mandatory)][string]$Icon, [Parameter(Mandatory)][string]$Destination)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$original = [System.Drawing.Icon]::new($Icon,256,256)
$image = $original.ToBitmap()
try {
    foreach ($asset in @(@('StoreLogo',50),@('Square44',44),@('Square150',150))) {
        $size = [int]$asset[1]
        $bitmap = [System.Drawing.Bitmap]::new($size,$size)
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        try {
            $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $graphics.DrawImage($image,0,0,$size,$size)
            $bitmap.Save((Join-Path $Destination ($asset[0]+'.png')), [System.Drawing.Imaging.ImageFormat]::Png)
        } finally {
            $graphics.Dispose()
            $bitmap.Dispose()
        }
    }
} finally {
    $image.Dispose()
    $original.Dispose()
}
