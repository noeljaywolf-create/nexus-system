# Optional upload scanner

**Default: no malware scanner is configured and no malware scan is performed.**
File format and permission checks still apply. Set `NEXUS_UPLOAD_SCAN_REQUIRED=1`
to reject uploads until a scanner is configured. This covers both document files
and conversation attachments.

## Configuration (operator-controlled)

Set `NEXUS_UPLOAD_SCAN_ARGV` to a JSON array of arguments, for example:

```json
["/usr/bin/clamscan", "--no-summary", "{file}"]
```

On Windows use an executable, not a `.bat`, `.cmd`, or PowerShell script; JSON
backslashes must be escaped. `{file}` must appear exactly once as a standalone
argument. Nexus passes a private temporary `upload.bin` path at that position.
Original filenames are never used in scanner paths or arguments. The executable
and all other arguments are trusted administrator configuration. Do not configure
a shell/interpreter expression that evaluates the file argument as code.

`NEXUS_UPLOAD_SCAN_CMD` is retired: leaving it set **rejects uploads**, even if
the new variable is also present. Migrate it to the JSON array and unset it.
Missing executables, malformed JSON, invalid timeouts, launch failures and scan
timeouts reject uploads with a generic 503. A nonzero scanner exit rejects the
upload with a generic 400. Diagnostics/command paths/output are not returned to
clients. Only a zero exit code authorizes storage; scanners must run synchronously
and must not report success before completing their inspection.

## Bounds and transaction tradeoff

`NEXUS_UPLOAD_SCAN_TIMEOUT` defaults to 20 seconds and must be a finite number
between 0.1 and 20 inclusive. No shell is launched, stdin is closed, and output is
discarded rather than buffered or captured through inherited pipes. Timeout
cleanup waits are separately capped at one second each (up to two additional
seconds on Windows). POSIX scanners get a new process group killed at completion;
Windows uses bounded `taskkill /T /F` plus direct-process kill as a fallback.
Tree cleanup is best effort, not a sandbox: scanners must not detach/daemonize,
and Windows children that detach before their parent exits cannot be guaranteed
to be reclaimed. OS process creation and filesystem I/O are not hard real-time.

Resource authorization precedes scanning, including existing document owner and
archive checks, new document project/record links, and attachment authorship.
The existing write transaction remains open during the scan to preserve upload
atomicity and its authorization snapshot. In SQLite this holds the writer lock
for the scan duration plus bounded cleanup and filesystem overhead. We deliberately
do not commit partially completed request/session/idempotency work merely to scan.
Choose a short timeout appropriate for your scanner. Moving scans outside the
transaction requires a separate staged-upload/re-authorization design.

This hook does not bundle a scanner, install signatures, sandbox uploaded files,
or guarantee detection. Configure scanner retention/remote-submission policies
privately; an operator-configured scanner can read all uploaded content it scans.
