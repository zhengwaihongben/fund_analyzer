cd /d "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\_tmp" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\_tmp" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\_tmp"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\_pytmp" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\_pytmp" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\_pytmp"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\.pytest_cache" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\.pytest_cache" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\.pytest_cache"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-bw0c9p9y" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-bw0c9p9y" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-bw0c9p9y"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-ctv112u5" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-ctv112u5" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-ctv112u5"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-fje4o7k1" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-fje4o7k1" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-fje4o7k1"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-vacbzu67" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-vacbzu67" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-vacbzu67"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-wto6in8x" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-wto6in8x" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-wto6in8x"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-xp6k9b6x" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-xp6k9b6x" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-xp6k9b6x"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-zbc6tie7" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-zbc6tie7" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-zbc6tie7"
takeown /f "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-_q6imp4f" /r /d y >nul 2>&1
icacls "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-_q6imp4f" /grant "user:(OI)(CI)F" /t >nul 2>&1
rd /s /q "C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer\pytest-cache-files-_q6imp4f"
dir /b | findstr /i "pytest-cache _tmp _pytmp"
pause
