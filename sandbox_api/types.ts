export interface BashSandboxExtended {
  executeCommand(
    command: string,
  ): Promise<{ stdout: string; stderr: string; exitCode: number }>;
  readFile(path: string): Promise<string>;
  readFileBinaryStream(path: string): AsyncIterable<Uint8Array>;
  writeFiles(
    files: Array<{ path: string; content: string | Uint8Array }>,
  ): Promise<void>;
}
export interface TerminalSize {
  cols: number;
  rows: number;
}
export interface SandboxTerminalSession {
  sendInput(data: string): Promise<void>;
  resize(size: TerminalSize): Promise<void>;
  close(): Promise<void>;
}
export interface Sandbox {
  sandboxType: string;
  isAvailable(): Promise<boolean>;
  executeCommandWithOpenNetwork(
    instanceId: string,
    envs: Record<string, string>,
    allowedDomains: string[],
    command: string,
  ): Promise<{ stdout: string; stderr: string; exitCode: number }>;
  createTerminalSession(
    instanceId: string,
    envs: Record<string, string>,
    allowedDomains: string[],
    size: TerminalSize,
    onData: (data: Uint8Array) => void,
    onExit: (exitCode?: number) => void,
  ): Promise<SandboxTerminalSession>;
  getBashSandbox(
    instanceId: string | null,
    envs: Record<string, string>,
    allowedDomains: string[],
    initCommands: string[],
  ): Promise<{
    createdInstanceId: string | null;
    sandbox: BashSandboxExtended;
  }>;
  destroySandbox(instanceId: string): Promise<void>;
}
