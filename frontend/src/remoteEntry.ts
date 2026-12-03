import '@/utils/browserDevElectronAPI'

// Install the browser bridge before evaluating application chunks that read it.
void import('./main')
