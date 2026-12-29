param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)][int]$Row,
    [switch]$Verify
)
$ErrorActionPreference = 'Stop'
$file = Get-Item -LiteralPath $Path
if ($file.Name -ne 'Validation.xlsx' -or $file.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint) -or
    -not $file.FullName.StartsWith([IO.Path]::GetTempPath(), [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Only a temporary QA workbook is allowed.'
}
$excel = New-Object -ComObject Excel.Application
try {
    $excel.Visible = $false
    $excel.DisplayAlerts = $false
    $excel.EnableEvents = $false
    $excel.AutomationSecurity = 3
    $book = $excel.Workbooks.Open($file.FullName, 0, [bool]$Verify)
    try {
        $sheet = $book.Worksheets.Item(1)
        if ($Verify) {
            $sheet.Calculate()
            if ($sheet.Cells.Item($Row, 4).Value2 -ne 15 -or -not $sheet.Cells.Item($Row, 5).HasFormula) {
                throw 'Missing ERP entry or formula.'
            }
            $sheet.Cells.Item($Row, 5).Value2.ToString([Globalization.CultureInfo]::InvariantCulture)
        } else {
            if ($book.ReadOnly) { throw 'Read-only workbook.' }
            $sheet.Cells.Item($Row, 1).Value2 = [DateTime]::Today.ToOADate()
            $sheet.Cells.Item($Row, 1).NumberFormatLocal = $sheet.Cells.Item(($Row - 1), 1).NumberFormatLocal
            $sheet.Cells.Item($Row, 2).Value2 = 'Versement'
            $sheet.Cells.Item($Row, 3).Value2 = [double]0
            $sheet.Cells.Item($Row, 4).Value2 = [double]10
            $sheet.Cells.Item($Row, 5).Formula = "=E$($Row - 1)+C$Row-D$Row"
            $sheet.Calculate()
            $book.Save()
        }
    } finally {
        $book.Close($false)
        if ($sheet) { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($sheet) }
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($book)
    }
} finally {
    $excel.Quit()
    [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($excel)
}
