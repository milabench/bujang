import React from 'react';
import { Text, type TextProps } from '@chakra-ui/react';

/**
 * Text that never widens its table column past `maxW`: clipped with an ellipsis, the full text on hover.
 *
 * The limit is on the text, not on the cell: browsers ignore max-width on a table cell (auto layout), so
 * a long id or name would push the column, then the table, past the screen. The default width follows
 * the window (a share of it, between a few characters and a ceiling).
 */
export const ClipText: React.FC<TextProps & { text?: string | null; maxW?: TextProps['maxW'] }> = ({
    text,
    children,
    maxW = 'clamp(8ch, 18vw, 40ch)',
    ...props
}) => (
    <Text
        as="span"
        display="block"
        maxW={maxW}
        overflow="hidden"
        textOverflow="ellipsis"
        whiteSpace="nowrap"
        title={text ?? (typeof children === 'string' ? children : undefined)}
        {...props}
    >
        {children ?? text}
    </Text>
);

/** The widths of the clipped columns: ids, display names, short values (cluster, user, ...) */
export const CLIP = {
    id: 'clamp(8ch, 14vw, 36ch)',
    name: 'clamp(10ch, 22vw, 48ch)',
    badge: 'clamp(6ch, 10vw, 20ch)',
    short: 'clamp(6ch, 8vw, 18ch)',
} as const;
