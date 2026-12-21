import React from 'react';
import { Box } from '@chakra-ui/react';
import { marked } from 'marked';

/**
 * Render Markdown as HTML, themed to match the rest of the UI.
 *
 * Raw HTML in the source is NOT rendered: every `<` is escaped before parsing. A note is written
 * by whoever runs the jobs, including an agent through MCP, and is then shown to everyone who
 * opens the page, so there is no reason to let it inject markup. The cost is that inline HTML and
 * autolinks (`<https://...>`) come out as text; ordinary links `[text](url)` work.
 */
const render = (text: string): string =>
    marked.parse(text.replace(/</g, '&lt;'), { async: false, gfm: true, breaks: false }) as string;

export const Markdown: React.FC<{ children: string }> = ({ children }) => {
    const html = React.useMemo(() => render(children), [children]);
    return (
        <Box
            className="bujang-markdown"
            color="var(--color-text)"
            fontSize="sm"
            lineHeight="1.6"
            css={{
                '& h1, & h2, & h3, & h4': { fontWeight: 'bold', color: 'var(--color-text)', marginTop: '1em' },
                '& h1': { fontSize: '1.4em' },
                '& h2': { fontSize: '1.2em' },
                '& h3': { fontSize: '1.05em' },
                '& h1:first-of-type, & h2:first-of-type, & h3:first-of-type': { marginTop: 0 },
                '& p': { marginBottom: '0.7em' },
                '& ul, & ol': { paddingLeft: '1.4em', marginBottom: '0.7em' },
                '& li': { marginBottom: '0.2em' },
                '& ul': { listStyleType: 'disc' },
                '& ol': { listStyleType: 'decimal' },
                '& a': { color: 'var(--color-primary)', textDecoration: 'underline' },
                '& code': {
                    fontFamily: 'var(--font-mono, monospace)',
                    fontSize: '0.9em',
                    background: 'var(--color-bg-subtle)',
                    padding: '0.1em 0.3em',
                    borderRadius: '3px',
                },
                '& pre': {
                    background: 'var(--color-bg-subtle)',
                    padding: '0.8em',
                    borderRadius: '4px',
                    overflowX: 'auto',
                    marginBottom: '0.7em',
                },
                '& pre code': { background: 'none', padding: 0 },
                '& blockquote': {
                    borderLeft: '3px solid var(--color-border)',
                    paddingLeft: '0.8em',
                    color: 'var(--color-text-muted)',
                    marginBottom: '0.7em',
                },
                '& table': { borderCollapse: 'collapse', marginBottom: '0.7em', fontSize: '0.95em' },
                '& th, & td': { border: '1px solid var(--color-border)', padding: '0.25em 0.6em', textAlign: 'left' },
                '& th': { background: 'var(--color-bg-subtle)', fontWeight: 'bold' },
                '& hr': { border: 0, borderTop: '1px solid var(--color-border)', margin: '1em 0' },
                // a figure is usually wider than the panel; without this it is clipped by the column
                '& img': {
                    maxWidth: '100%',
                    height: 'auto',
                    display: 'block',
                    borderRadius: '4px',
                    border: '1px solid var(--color-border)',
                    marginBottom: '0.6em',
                },
            }}
            dangerouslySetInnerHTML={{ __html: html }}
        />
    );
};
