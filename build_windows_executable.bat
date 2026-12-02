@echo off
REM Execute este arquivo depois de instalar as dependencias e o PyInstaller.
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name DivisorDePoligonos --paths src --collect-all geopandas --collect-all fiona --collect-all pyproj --collect-all shapely polygon_slicer_app.py
echo.
echo Executavel criado em dist\DivisorDePoligonos.exe
pause
