import type { ReactNode } from 'react';
import { createToaster } from '@chakra-ui/react';
import type { CreateToasterReturn } from '@chakra-ui/react';

export interface BujangToastOptions {
    title?: ReactNode;
    description?: ReactNode;
    type?: 'success' | 'error' | 'warning' | 'info' | 'loading';
    duration?: number;
    closable?: boolean;
}

export type BujangToastHandler = (options: BujangToastOptions) => void;

/** Toaster rendered by <BujangToaster/> when the host does not provide its own `toast` handler. */
export const bujangToaster: CreateToasterReturn = createToaster({
    placement: 'bottom-end',
    pauseOnPageIdle: true,
});

const defaultHandler: BujangToastHandler = (options) => {
    bujangToaster.create(options);
};

let currentHandler: BujangToastHandler = defaultHandler;

/** Set by BujangProvider. Passing undefined restores the built-in toaster. */
export function setBujangToastHandler(handler?: BujangToastHandler): void {
    currentHandler = handler ?? defaultHandler;
}

/** Internal toaster facade used by the views (same call shape as Chakra's toaster). */
export const toaster = {
    create: (options: BujangToastOptions) => currentHandler(options),
};
