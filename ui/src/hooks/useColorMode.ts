import { useEffect, useState } from 'react';
import { useBujang } from '../context';

const detectDark = (): boolean => {
    if (typeof document === 'undefined') return false;
    const el = document.documentElement;
    return (
        el.classList.contains('dark') ||
        el.getAttribute('data-theme') === 'dark' ||
        el.style.colorScheme === 'dark'
    );
};

/** 'dark' | 'light', from the provider override or the <html> class / data-theme (next-themes, Chakra). */
export function useColorMode(): { colorMode: 'light' | 'dark' } {
    const { colorMode: forced } = useBujang();
    const [dark, setDark] = useState(detectDark);

    useEffect(() => {
        if (forced || typeof MutationObserver === 'undefined') return;
        const observer = new MutationObserver(() => setDark(detectDark()));
        observer.observe(document.documentElement, {
            attributes: true,
            attributeFilter: ['class', 'data-theme', 'style'],
        });
        setDark(detectDark());
        return () => observer.disconnect();
    }, [forced]);

    return { colorMode: forced ?? (dark ? 'dark' : 'light') };
}
