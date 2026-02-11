@echo off
REM Extract and store all Instamart store IDs for Delhi (110001-110999) and Gurugram (122000-122999).
REM Uses --resume so already-discovered pincodes are skipped. Run in a terminal and leave until done.
cd /d "%~dp0"
echo Discovering store IDs for all Delhi and Gurugram pincodes...
echo Results: stores_by_pincode.json and config.json (pincodes + store_overrides)
echo.
python discover_stores.py --range 110001-110999 --range 122000-122999 --replace --resume --save-when-closed --flush 25
echo.
echo Done. Check stores_by_pincode.json and config.json
pause
