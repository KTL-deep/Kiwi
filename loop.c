#define COBJMACROS
#define INITGUID
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <stdlib.h>

// Lifetime extends through asynchronous activation, including timeout.
typedef struct {
 IActivateAudioInterfaceCompletionHandler handler;
 LONG refs;
 HANDLE event;
 HRESULT result;
 IAudioClient *client;
} Context;
static const GUID agile={0x94ea2b94,0xe9cc,0x49e0,{0xc0,0xff,0xee,0x64,0xca,0x8f,0x5b,0x90}};
typedef IActivateAudioInterfaceCompletionHandler Handler;
static ULONG WINAPI retain(Handler *h){return InterlockedIncrement(&((Context*)h)->refs);}
static ULONG WINAPI drop(Handler *h){
 Context *c=(Context*)h;
 ULONG n=InterlockedDecrement(&c->refs);
 if(!n){if(c->client)IAudioClient_Release(c->client);CloseHandle(c->event);free(c);}
 return n;
}
static HRESULT WINAPI query(Handler *h,REFIID id,void **out){
 *out=NULL;
 if(!IsEqualIID(id,&IID_IUnknown)&&!IsEqualIID(id,&agile)&&!IsEqualIID(id,&IID_IActivateAudioInterfaceCompletionHandler))return E_NOINTERFACE;
 *out=h;retain(h);return S_OK;
}
static HRESULT WINAPI done(Handler *h,IActivateAudioInterfaceAsyncOperation *op){
 Context *c=(Context*)h;IUnknown *obj=NULL;HRESULT res=E_FAIL;
 HRESULT hr=IActivateAudioInterfaceAsyncOperation_GetActivateResult(op,&res,&obj);
 c->result=FAILED(hr)?hr:res;
 if(SUCCEEDED(c->result))c->result=IUnknown_QueryInterface(obj,&IID_IAudioClient,(void**)&c->client);
 if(obj)IUnknown_Release(obj);
 SetEvent(c->event);return S_OK;
}
static IActivateAudioInterfaceCompletionHandlerVtbl vt={query,retain,drop,done};
typedef HRESULT(WINAPI *Activate)(LPCWSTR,REFIID,PROPVARIANT*,Handler*,IActivateAudioInterfaceAsyncOperation**);
#define TRY(x) do{hr=(x);if(FAILED(hr))goto end;}while(0)
__declspec(dllexport) HRESULT capture(DWORD pid,volatile LONG *state,void (*push)(const BYTE*,UINT32)){
 HRESULT hr=CoInitializeEx(NULL,COINIT_MULTITHREADED);
 if(FAILED(hr))return hr;
 Context *c=calloc(1,sizeof(Context));c->refs=1;c->handler.lpVtbl=&vt;c->event=CreateEventW(NULL,TRUE,FALSE,NULL);
 IActivateAudioInterfaceAsyncOperation *op=NULL;IAudioCaptureClient *audio=NULL;
 HMODULE mm=LoadLibraryExW(L"Mmdevapi.dll",NULL,LOAD_LIBRARY_SEARCH_SYSTEM32);
 Activate activate=(Activate)GetProcAddress(mm,"ActivateAudioInterfaceAsync");
 if(!activate){hr=E_NOTIMPL;goto end;}
 DWORD params[]={1,pid,0};
 PROPVARIANT var={0};var.vt=VT_BLOB;var.blob.cbSize=sizeof(params);var.blob.pBlobData=(BYTE*)params;
 TRY(activate(L"VAD\\Process_Loopback",&IID_IAudioClient,&var,&c->handler,&op));
 if(WaitForSingleObject(c->event,10000)!=WAIT_OBJECT_0){hr=E_PENDING;goto end;}
 TRY(c->result);
 WAVEFORMATEX fmt={WAVE_FORMAT_PCM,2,48000,192000,4,16,0};
 TRY(IAudioClient_Initialize(c->client,AUDCLNT_SHAREMODE_SHARED,AUDCLNT_STREAMFLAGS_LOOPBACK|AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,2000000,0,&fmt,NULL));
 TRY(IAudioClient_GetService(c->client,&IID_IAudioCaptureClient,(void**)&audio));
 TRY(IAudioClient_Start(c->client));
 InterlockedCompareExchange(state,1,0);
 while(*state==1){
  UINT32 n;BYTE *data;DWORD flags;
  TRY(IAudioCaptureClient_GetBuffer(audio,&data,&n,&flags,NULL,NULL));
  if(hr==AUDCLNT_S_BUFFER_EMPTY){Sleep(5);continue;}
  push((flags&AUDCLNT_BUFFERFLAGS_SILENT)?NULL:data,n);
  TRY(IAudioCaptureClient_ReleaseBuffer(audio,n));
 }
 IAudioClient_Stop(c->client);
end:
 if(audio)IAudioCaptureClient_Release(audio);
 if(op)IActivateAudioInterfaceAsyncOperation_Release(op);
 drop(&c->handler);CoUninitialize();return hr;
}
