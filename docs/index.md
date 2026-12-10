# Jitterbug

Why did my QNX thread miss its deadline? Jitterbug reads the QNX 8.0 kernel trace and tells you, with the evidence
and the fix. Source: [github.com/ItzAditya43/jitterbug](https://github.com/ItzAditya43/jitterbug)

- [Codelab: find out why your QNX control loop missed its deadline](codelab.html)
- Reports from real QNX 8.0 traces:
  - [Motor-control demo, semaphore used as a lock (the bug)](examples/motor-sem.html)
  - [Motor-control demo, mutex (the fix)](examples/motor-mutex.html)
  - [Priority inversion](examples/qnx800-inversion.html) · [with priority inheritance](examples/qnx800-inversion-pi.html)
  - [IPC stall](examples/qnx800-ipc.html) · [fixed channel](examples/qnx800-ipc-fixed.html)
  - [Preemption by a CPU hog](examples/qnx800-hog.html)
