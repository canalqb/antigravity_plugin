' Antigravity plugin canalqb - inicia o icone da systray em segundo plano (oculto)
' Com argumento --startup (registro do Windows) aguarda 5s antes de iniciar.
' Chamado pela pagina/botao sem argumentos: inicia imediatamente.
Option Explicit
Dim fso, sh, dir, script, extra, i, arg, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
script = dir & "\antigravity_tray.ps1"
If Not fso.FileExists(script) Then WScript.Quit 1
extra = ""
For i = 0 To WScript.Arguments.Count - 1
    arg = LCase(WScript.Arguments(i))
    If arg = "--startup" Or arg = "-startup" Then extra = " -Startup"
Next
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & script & """" & extra
sh.Run cmd, 0, False
