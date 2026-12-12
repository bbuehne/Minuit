<#
.SYNOPSIS
  Runs `uv run minuit` so that ending this script ends Minuit too.

.DESCRIPTION
  The startup task (scripts\install-startup.ps1) runs this script. `uv run`
  starts a chain of processes (uv, the minuit.exe launcher, the venv's
  python.exe, the real interpreter), and ending uv alone leaves the rest
  running: Stop-ScheduledTask used to leave Minuit listening on its port.

  This script first puts itself in a Windows job object set to end every
  process in it when the job's last handle closes. Everything it starts joins
  the job, so when the task is stopped (or this script ends any other way) the
  whole chain ends with it. If Minuit exits, this script starts it again.

  The task runs this script under `conhost.exe --headless`, so it has no
  window: on Windows 11 a console program otherwise opens in Windows Terminal,
  which ignores -WindowStyle Hidden, and closing that window ended Minuit.
#>
$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class MinuitJob {
    [StructLayout(LayoutKind.Sequential)]
    struct BasicLimits {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IoCounters {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct ExtendedLimits {
        public BasicLimits Basic;
        public IoCounters Io;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    const int ExtendedLimitInformation = 9;
    const uint KillOnJobClose = 0x2000;

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr CreateJobObject(IntPtr attributes, string name);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref ExtendedLimits info, uint length);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [DllImport("kernel32.dll")]
    static extern IntPtr GetCurrentProcess();

    // The handle is never closed on purpose: Windows closes it when this
    // process ends, and that is what ends the processes in the job.
    public static void JoinKillOnClose() {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw new System.ComponentModel.Win32Exception();
        var info = new ExtendedLimits();
        info.Basic.LimitFlags = KillOnJobClose;
        if (!SetInformationJobObject(job, ExtendedLimitInformation, ref info, (uint)Marshal.SizeOf(typeof(ExtendedLimits))))
            throw new System.ComponentModel.Win32Exception();
        if (!AssignProcessToJobObject(job, GetCurrentProcess()))
            throw new System.ComponentModel.Win32Exception();
    }
}
"@

[MinuitJob]::JoinKillOnClose()

Set-Location (Split-Path -Parent $PSScriptRoot)
$uv = (Get-Command uv -ErrorAction Stop).Source

# Task Scheduler's restart-on-failure covers a task that fails to start, not a
# program that exits, so the restart is done here: if Minuit stops for any
# reason, start it again, waiting longer after each quick failure (up to a
# minute) so a persistent problem such as a busy port does not spin. Stopping
# the task ends this loop too, through the job.
#
# Stopping the task ends only the process Task Scheduler started, which is the
# headless conhost above this script, not this script. So this script watches
# whatever started it and, once that is gone, exits; the job then ends the rest.
$parentId = (Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId
$parent = Get-Process -Id $parentId -ErrorAction SilentlyContinue  # holds a handle, so a reused id cannot fool HasExited
if ($null -eq $parent) { exit 1 }

$wait = 5
while ($true) {
    $started = Get-Date
    $minuit = Start-Process -FilePath $uv -ArgumentList "run", "minuit" -NoNewWindow -PassThru
    $null = $minuit.Handle  # keep the handle so ExitCode stays readable
    while (-not $minuit.WaitForExit(1000)) {
        if ($parent.HasExited) { exit 0 }
    }
    if ($parent.HasExited) { exit 0 }
    $code = $minuit.ExitCode
    if (((Get-Date) - $started).TotalMinutes -ge 5) { $wait = 5 } else { $wait = [Math]::Min($wait * 2, 60) }
    Write-Host "$(Get-Date -Format s) minuit exited with code $code; starting it again in $wait s"
    for ($s = 0; $s -lt $wait; $s++) {
        if ($parent.HasExited) { exit 0 }
        Start-Sleep -Seconds 1
    }
}
