#include <windows.h>
#include <wchar.h>
int WINAPI WinMain(HINSTANCE h,HINSTANCE prev,LPSTR cmd,int n){
 wchar_t dir[32768],exe[32768],args[]=L"pythonw.exe main.py";
 GetModuleFileNameW(NULL,dir,32768);*wcsrchr(dir,L'\\')=0;
 wcscat(dir,L"\\runtime");wcscpy(exe,dir);wcscat(exe,L"\\pythonw.exe");
 STARTUPINFOW si={sizeof(si)};PROCESS_INFORMATION pi={0};
 if(!CreateProcessW(exe,args,NULL,NULL,FALSE,0,NULL,dir,&si,&pi)){
 MessageBoxW(NULL,L"Kiwi: cannot start runtime. Extract the complete archive.",L"Kiwi",MB_ICONERROR);return 1;}
 CloseHandle(pi.hThread);CloseHandle(pi.hProcess);return 0;
}
