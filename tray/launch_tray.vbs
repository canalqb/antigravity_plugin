' Antigravity plugin canalqb - inicia o icone da systray em segundo plano (oculto)
Option Explicit
Dim fso, sh, dir, script, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
script = dir & "\antigravity_tray.ps1"
If Not fso.FileExists(script) Then WScript.Quit 1
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & script & """ -Startup"
sh.Run cmd, 0, False
