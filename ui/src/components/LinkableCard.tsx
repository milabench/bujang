import React, { useEffect } from 'react';
import { Box, Card, Heading, HStack, IconButton, Text, VStack } from '@chakra-ui/react';
import { useLocation, useNavigate } from 'react-router-dom';
import { LuLink } from 'react-icons/lu';
import { toaster } from '../toast';
import { Tooltip } from './tooltip';

/**
 * Scroll to the card named by the URL hash (/settings#ssh) once the page has its content
 * (`ready`), and again when the hash changes.
 */
export function useHashScroll(ready: boolean = true) {
    const { hash } = useLocation();
    useEffect(() => {
        if (!ready || !hash) return;
        const id = decodeURIComponent(hash.slice(1));
        // after the cards have rendered
        const timer = window.setTimeout(() => {
            document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }, 50);
        return () => window.clearTimeout(timer);
    }, [hash, ready]);
}

/**
 * A card with an anchor: `id` is its URL hash (/settings#ssh). The link button next to the title
 * goes there and copies the full link, to give someone the card itself. The card the URL names is
 * outlined.
 */
export const LinkableCard: React.FC<{
    id: string;
    icon?: React.ReactNode;
    title: string;
    subtitle?: React.ReactNode;
    actions?: React.ReactNode;
    children: React.ReactNode;
}> = ({ id, icon, title, subtitle, actions, children }) => {
    const location = useLocation();
    const navigate = useNavigate();
    const targeted = decodeURIComponent(location.hash.slice(1)) === id;

    const copyLink = () => {
        navigate({ pathname: location.pathname, search: location.search, hash: id }, { replace: true });
        const url = `${window.location.origin}${location.pathname}${location.search}#${encodeURIComponent(id)}`;
        navigator.clipboard?.writeText(url).then(
            () => toaster.create({ title: 'Link copied', description: url, type: 'success', duration: 2500 }),
            () => undefined,
        );
    };

    return (
        <Card.Root
            id={id}
            bg="var(--color-bg-card)"
            border="1px solid"
            borderColor={targeted ? 'var(--color-primary)' : 'var(--color-border)'}
            boxShadow={targeted ? '0 0 0 1px var(--color-primary)' : undefined}
            scrollMarginTop="16px"
            className="bujang-linkable-card"
        >
            <Card.Header pb={2}>
                <HStack justify="space-between" align="start" gap={4} wrap="wrap">
                    <VStack align="start" gap={1}>
                        <HStack gap={2} color="var(--color-text)">
                            {icon}
                            <Heading size="md">{title}</Heading>
                            <Tooltip content="Link to this card (copied)" showArrow>
                                <IconButton
                                    aria-label={`Link to ${title}`}
                                    size="2xs"
                                    variant="ghost"
                                    color="var(--color-text-muted)"
                                    onClick={copyLink}
                                >
                                    <LuLink />
                                </IconButton>
                            </Tooltip>
                        </HStack>
                        {subtitle && <Text fontSize="sm" color="var(--color-text-muted)">{subtitle}</Text>}
                    </VStack>
                    {actions}
                </HStack>
            </Card.Header>
            <Card.Body pt={2}>
                <VStack align="stretch" gap={4}>{children}</VStack>
            </Card.Body>
        </Card.Root>
    );
};

/** Numbered steps of a how-to (a card that walks someone through a setup). */
export const Steps: React.FC<{ steps: { title: React.ReactNode; body?: React.ReactNode }[] }> = ({ steps }) => (
    <VStack align="stretch" gap={2}>
        {steps.map((step, i) => (
            <HStack key={i} align="start" gap={3}>
                <Box
                    flexShrink={0}
                    w="22px"
                    h="22px"
                    borderRadius="full"
                    bg="var(--color-primary)"
                    color="white"
                    fontSize="xs"
                    fontWeight="bold"
                    display="flex"
                    alignItems="center"
                    justifyContent="center"
                >
                    {i + 1}
                </Box>
                <Box minW={0}>
                    <Text fontSize="sm" fontWeight="semibold" color="var(--color-text)">{step.title}</Text>
                    {step.body && <Box fontSize="sm" color="var(--color-text-muted)">{step.body}</Box>}
                </Box>
            </HStack>
        ))}
    </VStack>
);

export default LinkableCard;
