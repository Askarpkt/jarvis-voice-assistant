# Громкость записи микрофона по умолчанию (Windows Core Audio).
# Без параметров — показать уровень. С параметром -Set 90 — выставить 90%.
param([int]$Set = -1)
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
  int f1(); int f2(); int GetChannelCount(out uint c);
  int SetMasterVolumeLevel(float l, Guid g); int SetMasterVolumeLevelScalar(float l, Guid g);
  int GetMasterVolumeLevel(out float l); int GetMasterVolumeLevelScalar(out float l);
  int f8(); int f9(); int f10(); int f11(); int SetMute(bool m, Guid g); int GetMute(out bool m);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid id, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f1(); int GetDefaultAudioEndpoint(int flow, int role, out IMMDevice d); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator {}
public static class MicLevel {
  static IAudioEndpointVolume Ep() {
    var en = (IMMDeviceEnumerator)(new MMDeviceEnumerator()); IMMDevice d; en.GetDefaultAudioEndpoint(1, 0, out d);
    var iid = typeof(IAudioEndpointVolume).GUID; object o; d.Activate(ref iid, 23, IntPtr.Zero, out o);
    return (IAudioEndpointVolume)o;
  }
  public static string Get() { var e = Ep(); float s, db; bool m; e.GetMasterVolumeLevelScalar(out s); e.GetMasterVolumeLevel(out db); e.GetMute(out m);
    return String.Format("{0:0}% ({1:0.0} dB){2}", s * 100, db, m ? " MUTED" : ""); }
  public static void Set(float s) { var e = Ep(); e.SetMasterVolumeLevelScalar(s, Guid.Empty); e.SetMute(false, Guid.Empty); }
}
"@
if ($Set -ge 0) { [MicLevel]::Set($Set / 100.0) }
[MicLevel]::Get()
