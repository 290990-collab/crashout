@echo off
rem CRASHOUT, the PC optimizer console (live view + manual profile control)
rem In the classic console (desktop shortcut) make the window tall enough for the big title; Windows Terminal sizes itself.
if not defined WT_SESSION mode con: cols=112 lines=46
python -B "%~dp0pcopt.py"
