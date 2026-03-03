import { Toaster } from 'react-hot-toast';

export function ToastProvider() {
    return (
        <Toaster
            position="top-right"
            toastOptions={{
                duration: 3000,
                style: {
                    background: '#18181b',
                    color: '#fff',
                    border: '1px solid rgba(255, 255, 255, 0.1)',
                },
                success: {
                    iconTheme: {
                        primary: '#10b981',
                        secondary: '#18181b',
                    },
                },
                error: {
                    iconTheme: {
                        primary: '#ef4444',
                        secondary: '#18181b',
                    },
                },
            }}
        />
    );
}
