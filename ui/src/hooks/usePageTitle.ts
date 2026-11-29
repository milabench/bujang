import { useEffect } from 'react';
import { useBujang } from '../context';

function useDocumentTitle(title: string | null, suffix: string) {
    useEffect(() => {
        if (title === null) return;
        const previous = document.title;
        document.title = title ? `${title} - ${suffix}` : suffix;
        return () => {
            document.title = previous;
        };
    }, [title, suffix]);
}

/** Sets the page title through the host hook when provided, else document.title. */
export const usePageTitle = (title: string): void => {
    const { usePageTitle: hostHook, titleSuffix } = useBujang();
    useDocumentTitle(hostHook ? null : title, titleSuffix);
    // The host hook is expected to stay the same for the provider's lifetime.
    hostHook?.(title);
};
