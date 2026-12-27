' Lanceur silencieux Windows pour FABOuanes (0 fenetre cmd / console)
Option Explicit
Dim shell, fso, baseDir, launcherPath, batPath, pywPath, args, i, arg, lowerArg, needsConsole, hasEnv
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
launcherPath = fso.BuildPath(baseDir, "launcher.py")
batPath = fso.BuildPath(baseDir, "LANCER.bat")
shell.CurrentDirectory = baseDir

args = ""
needsConsole = False
For i = 0 To WScript.Arguments.Count - 1
    arg = WScript.Arguments(i)
    lowerArg = LCase(Trim(arg))
    If lowerArg = "--server" Or lowerArg = "--server-only" Or lowerArg = "--network-server" Or lowerArg = "--bootstrap-only" Or lowerArg = "--console" Or lowerArg = "--debug" Then
        needsConsole = True
    End If
    args = args & " """ & Replace(arg, """", """""") & """"
Next

Function FindPythonW(appDir)
    Dim env, localApp, progFiles, progFiles86, candidates, idx, p, pathEnv, dirs, d
    Set env = shell.Environment("PROCESS")
    localApp = env("LOCALAPPDATA")
    progFiles = env("ProgramFiles")
    progFiles86 = env("ProgramFiles(x86)")

    candidates = Array( _
        fso.BuildPath(appDir, ".venv\Scripts\pythonw.exe"), _
        fso.BuildPath(appDir, "venv\Scripts\pythonw.exe"), _
        localApp & "\Programs\Python\Python311\pythonw.exe", _
        localApp & "\Programs\Python\Python312\pythonw.exe", _
        localApp & "\Programs\Python\Python313\pythonw.exe", _
        "C:\Python311\pythonw.exe", _
        "C:\Python312\pythonw.exe", _
        "C:\Python313\pythonw.exe", _
        progFiles & "\Python311\pythonw.exe", _
        progFiles & "\Python312\pythonw.exe", _
        progFiles & "\Python313\pythonw.exe", _
        progFiles86 & "\Python311\pythonw.exe" _
    )

    For idx = 0 To UBound(candidates)
        p = candidates(idx)
        If Len(p) > 0 And fso.FileExists(p) Then
            FindPythonW = p
            Exit Function
        End If
    Next

    ' Recherche silencieuse dans PATH (sans shell.Exec ni cmd.exe)
    pathEnv = env("PATH")
    If Len(pathEnv) > 0 Then
        dirs = Split(pathEnv, ";")
        For idx = 0 To UBound(dirs)
            d = Trim(dirs(idx))
            If Len(d) > 0 Then
                p = fso.BuildPath(d, "pythonw.exe")
                If fso.FileExists(p) Then
                    FindPythonW = p
                    Exit Function
                End If
            End If
        Next
    End If
    FindPythonW = ""
End Function

If Not needsConsole And fso.FileExists(launcherPath) Then
    pywPath = FindPythonW(baseDir)
    hasEnv = fso.FileExists(fso.BuildPath(baseDir, ".env")) Or fso.FileExists(shell.ExpandEnvironmentStrings("%LOCALAPPDATA%\FABOuanes\.env"))
    If Len(pywPath) > 0 And hasEnv Then
        shell.Run """" & pywPath & """ """ & launcherPath & """" & args, 0, False
        WScript.Quit 0
    End If
End If

' Repli uniquement pour mode serveur / debug ou generation initiale .env
shell.Run """" & batPath & """" & args, 0, False
