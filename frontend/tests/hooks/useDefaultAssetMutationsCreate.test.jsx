/* global jest, describe, it, beforeEach, expect */
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from 'react-query';
import useDefaultAssetMutations from '../../src/assets/hooks/useDefaultAssetMutations';
import { axios } from '../../src/api';
import { enqueueSnackbar } from 'notistack';

jest.unmock('react-query');
jest.mock('../../src/api', () => ({ axios: { post: jest.fn() } }));
jest.mock('notistack', () => ({ enqueueSnackbar: jest.fn() }));

function renderCreateHook(onClose, form, onCreated) {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const wrapper = ({ children }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook(() => useDefaultAssetMutations(onClose, form, onCreated), { wrapper });
}

describe('instrument base creation errors', () => {
  beforeEach(() => jest.clearAllMocks());

  it('keeps a 400 validation response available to the form without closing or resetting it', async () => {
    axios.post.mockRejectedValueOnce({
      response: { status: 400, data: { tipo_de_servico: ['Este campo é obrigatório.'] } },
    });
    const onClose = jest.fn();
    const form = { reset: jest.fn() };
    const onCreated = jest.fn();
    const { result } = renderCreateHook(onClose, form, onCreated);

    act(() => result.current.mutateCreateDefaultAsset({ descricao: 'Termômetro' }));

    await waitFor(() => expect(result.current.submitErrorMessage).toBe(
      'Não foi possível criar o instrumento base. Revise os campos indicados.',
    ));
    expect(result.current.errorDefaultAsset).toEqual({
      tipo_de_servico: ['Este campo é obrigatório.'],
    });
    expect(enqueueSnackbar).toHaveBeenCalledWith(
      expect.stringContaining('instrumento base'),
      expect.objectContaining({ variant: 'error' }),
    );
    expect(onClose).not.toHaveBeenCalled();
    expect(form.reset).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
  });
});
