@echo off
chcp 65001 >nul
title 安装依赖
echo 正在安装依赖，请稍候...
python -m pip install --upgrade pip
python -m pip install pymupdf rapidocr_onnxruntime pillow openpyxl xlrd
echo.
echo 安装完成。
pause
