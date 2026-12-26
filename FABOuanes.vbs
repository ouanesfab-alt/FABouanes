' Lanceur silencieux Windows pour FABOuanes (sans fenetre console)
Dim shell, fso, baseDir, batPath, args, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
batPath = fso.BuildPath(baseDir, "LANCER.bat")
args = ""
For i = 0 To WScript.Arguments.Count - 1
    args = args & " """ & Replace(WScript.Arguments(i), """", """""") & """"
Next
shell.CurrentDirectory = baseDir
shell.Run """" & batPath & """" & args, 0, False
