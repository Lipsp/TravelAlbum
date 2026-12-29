@echo off
cd /d "%~dp0"
if exist data\ type nul > data\stop.flag
